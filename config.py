"""派生與掃描行為設定。改這裡即可，不必動主程式。"""

# ---- 啟用哪些鏈 ----
ENABLE_EVM = True   # Ethereum (BIP44 m/44'/60'/…)
ENABLE_SOL = True   # Solana (SLIP-0010 Ed25519)
ENABLE_BTC = True   # Bitcoin（細項見下方）

# ---- BTC 地址類型（僅在 ENABLE_BTC=True 時生效）----
BTC_LEGACY = True          # BIP44  P2PKH         1…     m/44'/0'/…
BTC_NESTED_SEGWIT = True   # BIP49  P2SH-P2WPKH   3…     m/49'/0'/…
BTC_NATIVE_SEGWIT = True   # BIP84  P2WPKH        bc1q…  m/84'/0'/…
BTC_TAPROOT = True         # BIP86  P2TR          bc1p…  m/86'/0'/…

# ---- 帳戶 / 地址索引範圍（皆為半開區間 [start, end)）----
# 帳戶編號：account' = ACCOUNT_START … ACCOUNT_END-1
# 錢包（地址）編號：index = ADDRESS_START … ADDRESS_END-1
ACCOUNT_START = 0
ACCOUNT_END = 4          # 預設跑 0' ~ 3'
ADDRESS_START = 0
ADDRESS_END = 5          # 預設跑 index 0 ~ 4

# ---- 掃描行為（也可被 CLI 覆寫）----
# 亂數種子；None = 不固定
RANDOM_SEED = None
# 最多處理幾組有效助記詞；0 = 跑完全部排列
VALID_LIMIT = 1
# 自訂詞庫路徑；None = 用 BIP-39 英文 2048 詞
WORDLIST_PATH = None
# 抽出幾個詞
WORD_COUNT = 12

# ---- 派生結果輸出 ----
# 每次執行附加寫入 OUTPUT_DIR；組號接續舊紀錄，同一組號對應同一組助記詞
OUTPUT_DIR = "output"
# 是否把派生地址寫入檔案
SAVE_ADDRESSES = True

# ---- 餘額查詢（check_balances.py；尚未併入 main.py）----
EVM_RPC_URL = "https://ethereum.publicnode.com"
MULTICALL3_ADDRESS = "0xcA11bde05977b3631167028862bE2a173976CA11"
EVM_MULTICALL_BATCH = 500
BTC_DUMP_PATH = "data/btc/btc_funded.tsv.gz"

# ---- 查詢進度（由 check_balances.py 自動更新；改回 0 可重查）----
# 已查過的地址筆數：依 output/evm.txt、output/btc.txt 由前往後累計
LAST_EVM_CHECKED = 0
LAST_BTC_CHECKED = 0
# 對應地址檔指紋；檔案內容變了會自動從頭查
LAST_EVM_SOURCE = ""
LAST_BTC_SOURCE = ""
