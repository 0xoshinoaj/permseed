import argparse
import json
import math
import os
import random
import time
import urllib.error
import urllib.request
from collections import Counter
from typing import Dict, Iterator, List, Optional, TextIO, Tuple

import config as cfg
from bip_utils.bip.bip39.bip39_mnemonic_utils import Bip39WordsListGetter
from bip_utils import (
    Bip32Slip10Ed25519,
    Bip39Languages,
    Bip39MnemonicValidator,
    Bip39SeedGenerator,
    Bip44,
    Bip44Changes,
    Bip44Coins,
    Bip49,
    Bip49Coins,
    Bip84,
    Bip84Coins,
    Bip86,
    Bip86Coins,
    SolAddrEncoder,
)

AddrRow = Tuple[str, str, str]  # (label, path, address)

# 輸出檔：label 前綴對應檔名（同一行號 = 同一組有效助記詞）
CHAIN_FILES = {
    "evm": "evm.txt",
    "sol": "sol.txt",
    "btc": "btc.txt",
}


def distinct_permutations(words: List[str]) -> Iterator[List[str]]:
    """依字典序產生不重複的全排列（支援詞表內有重複單字）。"""
    counts = Counter(words)
    unique_words = sorted(counts.keys())
    n = len(words)
    path: List[str] = []

    def backtrack() -> Iterator[List[str]]:
        if len(path) == n:
            yield path.copy()
            return
        for w in unique_words:
            if counts[w] > 0:
                counts[w] -= 1
                path.append(w)
                yield from backtrack()
                path.pop()
                counts[w] += 1

    yield from backtrack()


def load_dotenv(path: str = ".env") -> None:
    """讀取專案根目錄 .env；已存在的環境變數不覆寫。"""
    if not os.path.isfile(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key = key.strip()
            value = value.strip().strip("'").strip('"')
            os.environ.setdefault(key, value)


def distinct_permutation_total(words: List[str]) -> int:
    """不重複全排列總數：n! / (c1!·c2!…)."""
    total = math.factorial(len(words))
    for c in Counter(words).values():
        total //= math.factorial(c)
    return total


def format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h{m:02d}m{s:02d}s"
    if m:
        return f"{m}m{s:02d}s"
    return f"{s}s"


def progress_line(
    checked: int,
    total: int,
    valid_count: int,
    elapsed: float,
) -> str:
    pct = (checked / total * 100.0) if total else 0.0
    return (
        f"[進度] {pct:.4f}%｜排列 {checked:,}/{total:,}｜"
        f"有效助記詞 {valid_count:,}｜耗時 {format_duration(elapsed)}"
    )


def send_discord(webhook_url: str, content: str) -> None:
    if not webhook_url:
        return
    payload = json.dumps({"content": content}).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=payload,
        headers={"Content-Type": "application/json", "User-Agent": "bip-progress/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            resp.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"[通知] Discord 發送失敗：{exc}")


def _account_range() -> range:
    return range(cfg.ACCOUNT_START, cfg.ACCOUNT_END)


def _address_range() -> range:
    return range(cfg.ADDRESS_START, cfg.ADDRESS_END)


def _btc_coin_levels(seed: bytes) -> List[Tuple[str, int, object]]:
    """回傳 [(標籤, purpose, coin_ctx), …]，coin_ctx 已推到 Coin() 層。"""
    levels: List[Tuple[str, int, object]] = []
    if cfg.BTC_LEGACY:
        levels.append(
            ("BTC-LEGACY", 44, Bip44.FromSeed(seed, Bip44Coins.BITCOIN).Purpose().Coin())
        )
    if cfg.BTC_NESTED_SEGWIT:
        levels.append(
            ("BTC-NESTED", 49, Bip49.FromSeed(seed, Bip49Coins.BITCOIN).Purpose().Coin())
        )
    if cfg.BTC_NATIVE_SEGWIT:
        levels.append(
            ("BTC-NATIVE", 84, Bip84.FromSeed(seed, Bip84Coins.BITCOIN).Purpose().Coin())
        )
    if cfg.BTC_TAPROOT:
        levels.append(
            ("BTC-TAPROOT", 86, Bip86.FromSeed(seed, Bip86Coins.BITCOIN).Purpose().Coin())
        )
    return levels


def derive_addresses(mnemonic: str) -> List[AddrRow]:
    """依 config 對單一有效助記詞派生啟用的鏈／帳戶／索引地址。"""
    seed = Bip39SeedGenerator(mnemonic).Generate()
    results: List[AddrRow] = []

    eth_coin = None
    if cfg.ENABLE_EVM:
        eth_coin = Bip44.FromSeed(seed, Bip44Coins.ETHEREUM).Purpose().Coin()

    btc_levels = _btc_coin_levels(seed) if cfg.ENABLE_BTC else []

    sol_master = None
    if cfg.ENABLE_SOL:
        sol_master = Bip32Slip10Ed25519.FromSeed(seed)

    for acct in _account_range():
        eth_ext = (
            eth_coin.Account(acct).Change(Bip44Changes.CHAIN_EXT) if eth_coin is not None else None
        )
        btc_exts = [
            (label, purpose, coin.Account(acct).Change(Bip44Changes.CHAIN_EXT))
            for label, purpose, coin in btc_levels
        ]

        for idx in _address_range():
            if eth_ext is not None:
                eth_addr = eth_ext.AddressIndex(idx).PublicKey().ToAddress()
                results.append(("ETH", f"m/44'/60'/{acct}'/0/{idx}", eth_addr))

            for label, purpose, btc_ext in btc_exts:
                btc_addr = btc_ext.AddressIndex(idx).PublicKey().ToAddress()
                results.append((label, f"m/{purpose}'/0'/{acct}'/0/{idx}", btc_addr))

            if sol_master is not None:
                # Solana：Ed25519 (SLIP-0010)，協議僅支援硬化派生
                sol_path = f"m/44'/501'/{acct}'/0'/{idx}'"
                sol_key = sol_master.DerivePath(sol_path).PublicKey().RawCompressed().ToBytes()
                results.append(("SOL", sol_path, SolAddrEncoder.EncodeKey(sol_key)))

    return results


def _addresses_by_chain(rows: List[AddrRow]) -> Dict[str, List[str]]:
    grouped: Dict[str, List[str]] = {"evm": [], "sol": [], "btc": []}
    for label, _path, addr in rows:
        if label == "ETH":
            grouped["evm"].append(addr)
        elif label == "SOL":
            grouped["sol"].append(addr)
        elif label.startswith("BTC"):
            grouped["btc"].append(addr)
    return grouped


def _load_existing_mnemonics(path: str) -> Tuple[int, set]:
    """回傳 (下一個組號, 已記錄助記詞集合)。"""
    next_gid = 1
    seen = set()
    if not os.path.isfile(path):
        return next_gid, seen
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            gid_s, mnemonic = line.split("\t", 1)
            seen.add(mnemonic)
            next_gid = max(next_gid, int(gid_s) + 1)
    return next_gid, seen


def _open_output_files() -> Tuple[str, Optional[TextIO], Dict[str, TextIO], int, set]:
    """建立輸出目錄並以附加模式開啟。回傳 (目錄, mnemonics 檔, 各鏈檔, 下一個組號, 已有助記詞)。"""
    out_dir = cfg.OUTPUT_DIR
    os.makedirs(out_dir, exist_ok=True)

    mnem_fp: Optional[TextIO] = None
    chain_fps: Dict[str, TextIO] = {}
    next_gid, seen = 1, set()
    if not cfg.SAVE_ADDRESSES:
        return out_dir, mnem_fp, chain_fps, next_gid, seen

    mnem_path = os.path.join(out_dir, "mnemonics.txt")
    next_gid, seen = _load_existing_mnemonics(mnem_path)
    mnem_fp = open(mnem_path, "a", encoding="utf-8")
    enabled = []
    if cfg.ENABLE_EVM:
        enabled.append("evm")
    if cfg.ENABLE_SOL:
        enabled.append("sol")
    if cfg.ENABLE_BTC:
        enabled.append("btc")
    for key in enabled:
        chain_fps[key] = open(os.path.join(out_dir, CHAIN_FILES[key]), "a", encoding="utf-8")
    return out_dir, mnem_fp, chain_fps, next_gid, seen


def _write_group(
    valid_count: int,
    mnemonic: str,
    rows: List[AddrRow],
    mnem_fp: Optional[TextIO],
    chain_fps: Dict[str, TextIO],
) -> None:
    if mnem_fp is None:
        return
    mnem_fp.write(f"{valid_count}\t{mnemonic}\n")
    mnem_fp.flush()
    grouped = _addresses_by_chain(rows)
    for key, fp in chain_fps.items():
        fp.write(f"{valid_count}\t{' '.join(grouped[key])}\n")
        fp.flush()


def main() -> None:
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    try:
        notify_every = int(os.environ.get("NOTIFY_EVERY", "1000000"))
    except ValueError:
        notify_every = 1_000_000
    if notify_every < 0:
        notify_every = 0

    parser = argparse.ArgumentParser(description="隨機抽詞並窮舉排列派生 EVM/BTC/SOL 地址")
    parser.add_argument(
        "--seed",
        type=int,
        default=cfg.RANDOM_SEED,
        help="亂數種子（方便重現抽詞結果；預設讀 config.RANDOM_SEED）",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=cfg.VALID_LIMIT,
        help="最多處理幾組『有效』助記詞（0=全部；預設讀 config.VALID_LIMIT）",
    )
    parser.add_argument(
        "--wordlist",
        type=str,
        default=cfg.WORDLIST_PATH,
        help="自訂詞庫路徑（預設讀 config.WORDLIST_PATH；None 則用 BIP-39 英文）",
    )
    args = parser.parse_args()

    if args.wordlist:
        with open(args.wordlist, "r", encoding="utf-8") as f:
            pool = [line.strip() for line in f if line.strip()]
    else:
        wl = Bip39WordsListGetter.Instance().GetByLanguage(Bip39Languages.ENGLISH)
        pool = [wl.GetWordAtIdx(i) for i in range(wl.Length())]

    rng = random.Random(args.seed)
    drawn = rng.choices(pool, k=cfg.WORD_COUNT)
    total_perms = distinct_permutation_total(drawn)
    print(f"抽出的 {cfg.WORD_COUNT} 個詞：{drawn}")
    print(f"不重複排列總數：{total_perms:,}｜通知間隔：{notify_every:,} 次排列")
    print(
        f"範圍：account {cfg.ACCOUNT_START}..{cfg.ACCOUNT_END - 1}，"
        f"address {cfg.ADDRESS_START}..{cfg.ADDRESS_END - 1}｜"
        f"EVM={cfg.ENABLE_EVM} SOL={cfg.ENABLE_SOL} BTC={cfg.ENABLE_BTC}"
        + (
            f" (L={cfg.BTC_LEGACY} N49={cfg.BTC_NESTED_SEGWIT} "
            f"N84={cfg.BTC_NATIVE_SEGWIT} T86={cfg.BTC_TAPROOT})"
            if cfg.ENABLE_BTC
            else ""
        )
    )

    validator = Bip39MnemonicValidator(Bip39Languages.ENGLISH)
    checked = 0
    valid_count = 0

    out_dir, mnem_fp, chain_fps, next_gid, seen = _open_output_files()
    if cfg.SAVE_ADDRESSES:
        print(
            f"輸出目錄：{out_dir}/（附加寫入；下一組號 #{next_gid}；"
            f"已有 {len(seen)} 組助記詞）"
        )

    skipped_dup = 0
    started = time.monotonic()
    last_notified = 0
    try:
        for perm in distinct_permutations(drawn):
            checked += 1
            mnemonic = " ".join(perm)
            if validator.IsValid(mnemonic):
                if mnemonic in seen:
                    skipped_dup += 1
                else:
                    valid_count += 1
                    addrs = derive_addresses(mnemonic)
                    print(f"\n[有效 #{next_gid} | 第 {checked} 次排列] {mnemonic}")
                    for chain, path, addr in addrs:
                        print(f"  {chain:11s} | {path:24s} | {addr}")

                    _write_group(next_gid, mnemonic, addrs, mnem_fp, chain_fps)
                    seen.add(mnemonic)
                    next_gid += 1

            if notify_every > 0 and checked - last_notified >= notify_every:
                elapsed = time.monotonic() - started
                line = progress_line(checked, total_perms, valid_count, elapsed)
                print(line)
                send_discord(webhook_url, line)
                last_notified = checked

            if args.limit > 0 and valid_count >= args.limit:
                print(f"\n已達 --limit {args.limit} 上限停止（若要跑完全部排列請傳 --limit 0）。")
                break
    finally:
        if mnem_fp is not None:
            mnem_fp.close()
        for fp in chain_fps.values():
            fp.close()

    elapsed = time.monotonic() - started
    summary = (
        f"完成｜{progress_line(checked, total_perms, valid_count, elapsed)}｜"
        f"略過已存在 {skipped_dup}"
    )
    print(f"\n總計檢查排列：{checked:,}，本輪新增有效助記詞：{valid_count:,}，略過已存在：{skipped_dup}")
    print(f"本次查詢耗時：{format_duration(elapsed)}")
    print(progress_line(checked, total_perms, valid_count, elapsed))
    if cfg.SAVE_ADDRESSES:
        print(f"已附加寫入 {out_dir}/")
    # 結束時再通知一次，避免最後一段不足 notify_every 沒被報到
    if checked > 0 and checked != last_notified:
        send_discord(webhook_url, summary)


if __name__ == "__main__":
    main()
