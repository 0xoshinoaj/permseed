# permseed

BIP 助記詞排列派生

隨機抽取 BIP-39 詞彙、窮舉不重複排列，對通過 checksum 的有效助記詞派生 EVM / Bitcoin / Solana 地址。

## 環境需求

- Python 3.9+
- 依賴見 `requirements.txt`（主要為 [`bip-utils`](https://github.com/ebellocchia/bip_utils)）

## 安裝

```bash
cd 2026-12-19_bip

# 建議使用虛擬環境
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate

pip install -r requirements.txt
cp .env.example .env   # 填入 Discord webhook
```

## 執行

```bash
python main.py
```

常用參數（會覆寫 `config.py` 中的對應預設）：

```bash
python main.py --seed 42          # 固定亂數種子，方便重現抽詞
python main.py --limit 1          # 最多處理幾組有效助記詞（0 = 全部）
python main.py --wordlist my.txt  # 自訂詞庫（每行一詞）
```

## 設定（`config.py`）

| 項目 | 說明 |
|------|------|
| `ENABLE_EVM` / `ENABLE_SOL` / `ENABLE_BTC` | 是否派生該鏈 |
| `BTC_LEGACY` / `BTC_NESTED_SEGWIT` / `BTC_NATIVE_SEGWIT` / `BTC_TAPROOT` | BTC 地址類型（1… / 3… / bc1q… / bc1p…） |
| `ACCOUNT_START` / `ACCOUNT_END` | 帳戶編號範圍 `[start, end)` |
| `ADDRESS_START` / `ADDRESS_END` | 地址索引範圍 `[start, end)` |
| `RANDOM_SEED` / `VALID_LIMIT` / `WORDLIST_PATH` / `WORD_COUNT` | 抽詞與掃描行為 |
| `.env` 的 `DISCORD_WEBHOOK_URL` / `NOTIFY_EVERY` | Discord 通知；預設每檢查 100 萬次排列通知一次 |

## 輸出檔（`output/`）

每次執行會**附加**寫入（不會清掉舊紀錄）；已出現過的助記詞會略過：

| 檔案 | 內容 |
|------|------|
| `mnemonics.txt` | `組號<TAB>助記詞`，一行一組有效助記詞 |
| `evm.txt` | `組號<TAB>該組全部 EVM 地址`（空白分隔） |
| `sol.txt` | 同上，Solana |
| `btc.txt` | 同上，含已啟用的 Legacy / Nested / Native / Taproot |

同一組號在各檔對應同一組助記詞。關閉某鏈時不會產生該鏈檔。可用 `OUTPUT_DIR`、`SAVE_ADDRESSES` 調整。

## 下載 BTC funded 清單

BTC 離線比對使用 [Loyce](http://addresses.loyce.club/) 的「有餘額地址 + 餘額」TSV。清單約每日更新；請先到網站確認最新日期。

注意：

- `..._LATEST.tsv.gz` 的直接 HTTP 目前會 404，請改抓**帶日期**的檔名
- 下載後存成 `data/btc/btc_funded.tsv.gz`（對應 `config.py` 的 `BTC_DUMP_PATH`）
- 保持 `.gz` 即可，不必解壓；約 1.7 GB
- `data/` 已在 `.gitignore`，不會進版控

```bash
mkdir -p data/btc

# 把日期換成網站上的最新一天，例如 December_18_2026
curl -L -C - -o data/btc/btc_funded.tsv.gz \
  "http://addresses.loyce.club/blockchair_bitcoin_addresses_and_balance_December_18_2026.tsv.gz"

# 確認壓縮檔完整
gzip -t data/btc/btc_funded.tsv.gz

# 看前幾行（格式：address<TAB>balance，balance 單位為 satoshi）
gzip -dc data/btc/btc_funded.tsv.gz | head
```

若要每日更新，站方建議改用 torrent：

```text
http://addresses.loyce.club/blockchair_bitcoin_addresses_and_balance_LATEST.tsv.gz.torrent
```

下載完成後即可跑 `python check_balances.py --btc`。

## 餘額查詢（獨立腳本）

查詢流程刻意不寫進 `main.py`，方便之後再決定怎麼併進派生流程。

```bash
# 先跑 main.py 產生 output/ 後再查
python check_balances.py          # EVM + BTC
python check_balances.py --evm    # 只查 EVM（Multicall3，預設每批 500）
python check_balances.py --btc    # 只比對 BTC 離線清單
python check_balances.py --reset  # 忽略進度，從頭查
```

- **EVM**：讀 `output/evm.txt`，Multicall3 `getEthBalance`，RPC / 批次大小見 `config.py`
- **BTC**：讀 `output/btc.txt`，串流比對 `data/btc/btc_funded.tsv.gz`（不必整份載入記憶體）
- **SOL**：暫緩
- 命中（餘額 > 0）寫入 `output/hits_evm.txt`、`output/hits_btc.txt`
- 查完後會把已查筆數寫回 `config.py` 的 `LAST_EVM_CHECKED` / `LAST_BTC_CHECKED`，下次從該筆接續。若地址檔只是追加新行，會保留舊進度；若檔案被改短或整份重寫，才從頭查。

相關設定：`EVM_RPC_URL`、`EVM_MULTICALL_BATCH`、`BTC_DUMP_PATH`、`LAST_EVM_CHECKED`、`LAST_BTC_CHECKED`。

## 派生路徑摘要

- **ETH**：`m/44'/60'/{account}'/0/{index}`
- **BTC Legacy**：`m/44'/0'/…`
- **BTC Nested SegWit**：`m/49'/0'/…`
- **BTC Native SegWit**：`m/84'/0'/…`
- **BTC Taproot**：`m/86'/0'/…`
- **SOL**：`m/44'/501'/{account}'/0'/{index}'`（全部硬化）

> 注意：12 個互異詞的全排列可達 `12!` 量級，預設 `--limit 1` 只處理一組有效助記詞。若要跑完全部請設 `--limit 0` 或 `VALID_LIMIT = 0`，並預留足夠時間。
