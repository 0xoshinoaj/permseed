"""獨立餘額查詢：讀 output/ 派生結果，EVM 走 Multicall3，BTC 對離線清單。

之後若要併進 main.py，可直接重用：
  load_group_addresses() / check_evm_balances() / check_btc_offline()
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from Crypto.Hash import keccak

import config as cfg

# group_id -> list of addresses（保留派生順序）
GroupAddrs = Dict[int, List[str]]
# address(lower/normalized) -> [(group_id, original_address), ...]
AddrIndex = Dict[str, List[Tuple[int, str]]]


def _keccak256(data: bytes) -> bytes:
    h = keccak.new(digest_bits=256)
    h.update(data)
    return h.digest()


def _selector(signature: str) -> bytes:
    return _keccak256(signature.encode("ascii"))[:4]


def _pad32(data: bytes) -> bytes:
    return data.rjust(32, b"\x00")


def _encode_address(addr: str) -> bytes:
    raw = addr.lower().removeprefix("0x")
    if len(raw) != 40:
        raise ValueError(f"無效 EVM 地址：{addr}")
    return _pad32(bytes.fromhex(raw))


def _encode_bytes(data: bytes) -> bytes:
    pad_len = (32 - (len(data) % 32)) % 32
    return len(data).to_bytes(32, "big") + data + (b"\x00" * pad_len)


def encode_get_eth_balance(addr: str) -> bytes:
    return _selector("getEthBalance(address)") + _encode_address(addr)


def encode_aggregate3(calls: Sequence[Tuple[str, bool, bytes]]) -> bytes:
    """ABI-encode Multicall3.aggregate3((address,bool,bytes)[])."""
    # head: offset to dynamic array
    out = bytearray(_selector("aggregate3((address,bool,bytes)[])"))
    out += (32).to_bytes(32, "big")

    n = len(calls)
    # 動態 tuple 陣列：offset 相對於「offset 表」起點（不含 length word）
    tails: List[bytes] = []
    offsets: List[int] = []
    cursor = n * 32
    for target, allow_failure, call_data in calls:
        offsets.append(cursor)
        # tuple: address, bool, offset-to-bytes, then bytes payload
        tuple_head = (
            _encode_address(target)
            + (1 if allow_failure else 0).to_bytes(32, "big")
            + (96).to_bytes(32, "big")
        )
        encoded = tuple_head + _encode_bytes(call_data)
        tails.append(encoded)
        cursor += len(encoded)

    out += n.to_bytes(32, "big")
    for off in offsets:
        out += off.to_bytes(32, "big")
    for tail in tails:
        out += tail
    return bytes(out)


def decode_aggregate3(result_hex: str) -> List[Tuple[bool, bytes]]:
    raw = bytes.fromhex(result_hex.removeprefix("0x"))
    if len(raw) < 64:
        raise ValueError("Multicall3 回傳過短")

    def u256(offset: int) -> int:
        return int.from_bytes(raw[offset : offset + 32], "big")

    arr_offset = u256(0)
    n = u256(arr_offset)
    results: List[Tuple[bool, bytes]] = []
    for i in range(n):
        # each element is dynamic tuple -> offset relative to array data start (after length)
        elem_offset = u256(arr_offset + 32 + i * 32)
        base = arr_offset + 32 + elem_offset
        success = u256(base) != 0
        bytes_offset = u256(base + 32)
        data_pos = base + bytes_offset
        data_len = u256(data_pos)
        data = raw[data_pos + 32 : data_pos + 32 + data_len]
        results.append((success, data))
    return results


def rpc_call(method: str, params: list, rpc_url: str, timeout: float = 60.0) -> object:
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    req = urllib.request.Request(
        rpc_url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "bip-balance-check/1.0"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode())
    if "error" in body:
        raise RuntimeError(f"RPC error: {body['error']}")
    return body["result"]


def eth_call(data: bytes, rpc_url: str, to: str) -> str:
    result = rpc_call(
        "eth_call",
        [{"to": to, "data": "0x" + data.hex()}, "latest"],
        rpc_url=rpc_url,
    )
    if not isinstance(result, str):
        raise RuntimeError(f"eth_call 回傳異常：{result!r}")
    return result


def load_mnemonics(path: str) -> Dict[int, str]:
    mapping: Dict[int, str] = {}
    if not os.path.isfile(path):
        return mapping
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            gid_s, mnemonic = line.split("\t", 1)
            mapping[int(gid_s)] = mnemonic
    return mapping


def file_fingerprint(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def flatten_records(groups: GroupAddrs) -> List[Tuple[int, str]]:
    records: List[Tuple[int, str]] = []
    for gid, addrs in groups.items():
        for addr in addrs:
            records.append((gid, addr))
    return records


def groups_from_records(records: Sequence[Tuple[int, str]]) -> GroupAddrs:
    groups: GroupAddrs = {}
    for gid, addr in records:
        groups.setdefault(gid, []).append(addr)
    return groups


def resolve_resume_offset(
    chain: str,
    source_path: str,
    total: int,
    last_checked: int,
    last_source: str,
) -> Tuple[int, str]:
    """回傳 (起始偏移, 目前檔案指紋)。地址檔變了或進度超出範圍就從頭。"""
    fingerprint = file_fingerprint(source_path)
    offset = max(0, int(last_checked))
    if offset > total:
        print(f"[{chain}] 上次進度 {offset} 超過目前總筆數 {total}，進度重設為 0")
        offset = 0
    elif last_source and last_source != fingerprint:
        if total > offset:
            print(f"[{chain}] 地址檔已追加，保留進度 {offset}，從第 {offset + 1} 筆接續")
        else:
            print(f"[{chain}] 地址檔已變更，進度重設為 0")
            offset = 0
    if offset:
        print(f"[{chain}] 從第 {offset + 1} 筆接續（已完成 {offset}/{total}）")
    return offset, fingerprint


def update_config_progress(chain: str, checked: int, source: str) -> None:
    """把進度寫回 config.py，方便下次接續。"""
    cfg_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "config.py")
    with open(cfg_path, "r", encoding="utf-8") as f:
        text = f.read()

    replacements = {
        f"LAST_{chain}_CHECKED": str(int(checked)),
        f"LAST_{chain}_SOURCE": repr(source),
    }
    for name, value in replacements.items():
        pattern = rf"^{name}\s*=\s*.*$"
        repl = f"{name} = {value}"
        new_text, n = re.subn(pattern, repl, text, count=1, flags=re.MULTILINE)
        if n != 1:
            raise RuntimeError(f"無法在 config.py 更新 {name}")
        text = new_text

    with open(cfg_path, "w", encoding="utf-8") as f:
        f.write(text)

    setattr(cfg, f"LAST_{chain}_CHECKED", int(checked))
    setattr(cfg, f"LAST_{chain}_SOURCE", source)


def load_existing_hits(path: str) -> List[Tuple[int, str, int]]:
    rows: List[Tuple[int, str, int]] = []
    if not os.path.isfile(path):
        return rows
    with open(path, "r", encoding="utf-8") as f:
        header = True
        for line in f:
            line = line.strip()
            if not line:
                continue
            if header:
                header = False
                if line.startswith("group\t"):
                    continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            rows.append((int(parts[0]), parts[1], int(parts[2])))
    return rows


def load_group_addresses(path: str) -> GroupAddrs:
    groups: GroupAddrs = {}
    if not os.path.isfile(path):
        return groups
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            gid_s, rest = line.split("\t", 1)
            addrs = rest.split()
            groups[int(gid_s)] = addrs
    return groups


def build_addr_index(groups: GroupAddrs, normalize) -> AddrIndex:
    index: AddrIndex = {}
    for gid, addrs in groups.items():
        for addr in addrs:
            key = normalize(addr)
            index.setdefault(key, []).append((gid, addr))
    return index


def normalize_evm(addr: str) -> str:
    return addr.lower()


def normalize_btc(addr: str) -> str:
    # bech32 大小寫不敏感；Base58 保持原樣
    if addr.lower().startswith("bc1"):
        return addr.lower()
    return addr


def chunked(items: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def check_evm_balances(
    records: Sequence[Tuple[int, str]],
    rpc_url: str,
    batch_size: int,
    multicall: str,
    retries: int = 3,
    progress_cb=None,
) -> List[Tuple[int, str, int]]:
    """依檔案順序查詢 records。回傳 [(group_id, address, balance_wei), ...]。"""
    hits_or_all: List[Tuple[int, str, int]] = []
    total = len(records)
    print(f"[EVM] 本輪待查地址 {total} 個，每批 {batch_size}，RPC={rpc_url}")

    for batch_i, start in enumerate(range(0, total, batch_size), start=1):
        batch = records[start : start + batch_size]
        calls = [
            (multicall, True, encode_get_eth_balance(addr))
            for _gid, addr in batch
        ]
        data = encode_aggregate3(calls)

        last_err: Optional[Exception] = None
        decoded: Optional[List[Tuple[bool, bytes]]] = None
        for attempt in range(1, retries + 1):
            try:
                result_hex = eth_call(data, rpc_url=rpc_url, to=multicall)
                decoded = decode_aggregate3(result_hex)
                break
            except (urllib.error.URLError, TimeoutError, RuntimeError, ValueError) as exc:
                last_err = exc
                print(f"[EVM] 第 {batch_i} 批失敗（嘗試 {attempt}/{retries}）：{exc}")
                time.sleep(1.5 * attempt)
        if decoded is None:
            raise RuntimeError(f"[EVM] 第 {batch_i} 批最終失敗：{last_err}")
        if len(decoded) != len(batch):
            raise RuntimeError(
                f"[EVM] 第 {batch_i} 批回傳數量不符：got {len(decoded)} expect {len(batch)}"
            )

        for (gid, addr), (ok, ret) in zip(batch, decoded):
            if not ok or len(ret) < 32:
                print(f"[EVM] 查詢失敗：{addr}")
                continue
            balance = int.from_bytes(ret[-32:], "big")
            hits_or_all.append((gid, addr, balance))

        done = min(start + batch_size, total)
        print(f"[EVM] 本輪進度 {done}/{total}")
        if progress_cb is not None:
            progress_cb(done)

    return hits_or_all


def check_btc_offline(
    groups: GroupAddrs,
    dump_path: str,
) -> List[Tuple[int, str, int]]:
    """串流讀取 Loyce tsv.gz，只比對我們派生出的地址。回傳命中且餘額>0 的列。"""
    if not os.path.isfile(dump_path):
        raise FileNotFoundError(f"找不到 BTC 離線檔：{dump_path}")

    index = build_addr_index(groups, normalize_btc)
    wanted = set(index.keys())
    print(f"[BTC] 待比對地址 {len(wanted)} 個，離線檔={dump_path}")

    hits: List[Tuple[int, str, int]] = []
    scanned = 0
    open_fn = gzip.open if dump_path.endswith(".gz") else open
    with open_fn(dump_path, "rt", encoding="utf-8", errors="replace") as f:
        for line in f:
            scanned += 1
            line = line.strip()
            if not line:
                continue
            parts = line.split()
            if len(parts) < 2:
                continue
            addr, bal_s = parts[0], parts[1]
            if addr.lower() == "address":
                continue
            key = normalize_btc(addr)
            if key not in wanted:
                if scanned % 5_000_000 == 0:
                    print(f"[BTC] 已掃描清單 {scanned:,} 行…")
                continue
            try:
                balance = int(bal_s)
            except ValueError:
                continue
            if balance <= 0:
                continue
            for gid, original in index[key]:
                hits.append((gid, original, balance))
            if scanned % 5_000_000 == 0:
                print(f"[BTC] 已掃描清單 {scanned:,} 行…")

    print(f"[BTC] 清單掃描完成，共 {scanned:,} 行，命中 {len(hits)} 筆")
    return hits


def write_hits(
    path: str,
    hits: Sequence[Tuple[int, str, int]],
    mnemonics: Dict[int, str],
    unit: str,
) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("group\taddress\tbalance\tunit\tmnemonic\n")
        for gid, addr, bal in hits:
            mnem = mnemonics.get(gid, "")
            f.write(f"{gid}\t{addr}\t{bal}\t{unit}\t{mnem}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="對 output/ 派生地址查 EVM 餘額 / 比對 BTC 離線清單")
    parser.add_argument("--evm", action="store_true", help="只跑 EVM Multicall3")
    parser.add_argument("--btc", action="store_true", help="只跑 BTC 離線比對")
    parser.add_argument("--all-balances", action="store_true", help="輸出含 0 餘額（預設只列 >0）")
    parser.add_argument("--reset", action="store_true", help="忽略上次進度，從頭查詢")
    args = parser.parse_args()

    # 都不指定就兩邊都跑；只加 --evm / --btc 則只跑該側
    run_evm = args.evm or not args.btc
    run_btc = args.btc or not args.evm

    out_dir = cfg.OUTPUT_DIR
    mnemonics = load_mnemonics(os.path.join(out_dir, "mnemonics.txt"))

    if run_evm:
        evm_path = os.path.join(out_dir, "evm.txt")
        evm_groups = load_group_addresses(evm_path)
        if not evm_groups:
            print("[EVM] 找不到 output/evm.txt，略過")
        else:
            records = flatten_records(evm_groups)
            total = len(records)
            if args.reset:
                offset, fingerprint = 0, file_fingerprint(evm_path)
                print("[EVM] --reset：從頭查詢")
            else:
                offset, fingerprint = resolve_resume_offset(
                    "EVM",
                    evm_path,
                    total,
                    cfg.LAST_EVM_CHECKED,
                    cfg.LAST_EVM_SOURCE,
                )
            hits_path = os.path.join(out_dir, "hits_evm.txt")
            prev_hits = [] if offset == 0 else load_existing_hits(hits_path)
            remaining = records[offset:]
            if not remaining:
                print(f"[EVM] 已全部查完（{total}/{total}），無需再查")
                update_config_progress("EVM", total, fingerprint)
            else:
                def _save_evm_progress(done_this_round: int) -> None:
                    update_config_progress("EVM", offset + done_this_round, fingerprint)

                rows = check_evm_balances(
                    remaining,
                    rpc_url=cfg.EVM_RPC_URL,
                    batch_size=cfg.EVM_MULTICALL_BATCH,
                    multicall=cfg.MULTICALL3_ADDRESS,
                    progress_cb=_save_evm_progress,
                )
                positive = [r for r in rows if r[2] > 0]
                show = rows if args.all_balances else positive
                print(f"[EVM] 完成：本輪查到 {len(rows)} 筆，餘額>0：{len(positive)}")
                for gid, addr, bal in show:
                    eth = bal / 10**18
                    print(f"  #{gid} {addr}  {bal} wei  ({eth:.8f} ETH)")
                merged = prev_hits + positive
                write_hits(hits_path, merged, mnemonics, unit="wei")
                update_config_progress("EVM", offset + len(remaining), fingerprint)
                print(f"[EVM] 進度已寫入 config.py：LAST_EVM_CHECKED={cfg.LAST_EVM_CHECKED}")
                print(f"[EVM] 命中寫入 {hits_path}")

    if run_btc:
        btc_path = os.path.join(out_dir, "btc.txt")
        btc_groups = load_group_addresses(btc_path)
        if not btc_groups:
            print("[BTC] 找不到 output/btc.txt，略過")
        else:
            records = flatten_records(btc_groups)
            total = len(records)
            if args.reset:
                offset, fingerprint = 0, file_fingerprint(btc_path)
                print("[BTC] --reset：從頭比對")
            else:
                offset, fingerprint = resolve_resume_offset(
                    "BTC",
                    btc_path,
                    total,
                    cfg.LAST_BTC_CHECKED,
                    cfg.LAST_BTC_SOURCE,
                )
            hits_path = os.path.join(out_dir, "hits_btc.txt")
            prev_hits = [] if offset == 0 else load_existing_hits(hits_path)
            remaining = records[offset:]
            if not remaining:
                print(f"[BTC] 已全部比對完（{total}/{total}），無需再掃")
                update_config_progress("BTC", total, fingerprint)
            else:
                try:
                    hits = check_btc_offline(groups_from_records(remaining), cfg.BTC_DUMP_PATH)
                except FileNotFoundError as exc:
                    print(f"[BTC] {exc}")
                    print("[BTC] 請先下載 Loyce 清單到 config.BTC_DUMP_PATH")
                else:
                    print(f"[BTC] 本輪餘額>0 命中：{len(hits)}")
                    for gid, addr, bal in hits:
                        print(f"  #{gid} {addr}  {bal} sat  ({bal / 1e8:.8f} BTC)")
                    write_hits(hits_path, prev_hits + hits, mnemonics, unit="satoshi")
                    update_config_progress("BTC", offset + len(remaining), fingerprint)
                    print(f"[BTC] 進度已寫入 config.py：LAST_BTC_CHECKED={cfg.LAST_BTC_CHECKED}")
                    print(f"[BTC] 命中寫入 {hits_path}")

    print("[SOL] 暫緩，未查詢")


if __name__ == "__main__":
    main()
