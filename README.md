# Game Trend Radar — Twitch 獨立後端

收集入口已依 domain、application、adapters、state 與 jobs 分層；實作映射、相容入口與後續工作見[後端架構](docs/backend-architecture.md)。

保留總觀眾數達 **7,000 人**且有新作線索的 Twitch 遊戲，同時加入既有 Steam 公開清單中**上市前 14 天到上市後未滿 30 天**、能確認對應 Twitch 類別的遊戲。搶先體驗和正式上市各算一次上市，各記一段，中間只靠達 7,000 人恢復記錄（見「每次上市各記一段」）。Steam 入口不套用 7,000 人門檻；沒有 Steam 商品的主機、手機等 Twitch 新作仍獨立觀測。每小時依 Twitch 類別 ID 收集，重疊來源只查一次，圖片沿用 Twitch 封面。紀錄總觀眾數、開台實況主人數及**每台觀眾數的中位數**，並獨立管理 Twitch「全新」標記的驗證狀態。顯示用的**篩選中位數**只納入免費追隨者 **> 1,000**、且當次觀眾 **≥ 10** 的直播台。

## 執行狀態

2026-10-01 **16:44（台灣）** 的[部署收集](https://github.com/danielet087/game-trend-radar-twitch-backend/actions/runs/36837900593)已完成真實 API 查詢並發布，前端 Pages 部署亦成功。當次 106 款 Steam 清單有 104 款日期一致，102 款找到官方 ID 鏈對照；23 款近期上市中 22 款已配對、1 款待配對。既有 24 款 Twitch 追蹤全數保留，加上 Steam 來源後為 39 個類別（7 個來源重疊），當次全部篩選中位數查詢完整。這是該次快照的驗證數量，不是固定清單上限，也不代表官方「全新」標記已自動確認。

2026-10-03 起，六項定時工作統一由既有 [Cloudflare 排程控制器](scheduler/cloudflare/README.md) 觸發。Twitch 仍在每小時第 05 分檢查本小時是否已發布完整基礎量測，缺資料且沒有執行中的工作時才觸發既有 Python workflow。每日 Steam 發現、官方 Followers 補漏、成長追蹤、內容對帳與前端分析亦由同一 Worker 按原時間派發；六項 GitHub 原生 `schedule` 已移除。官方 Followers 整點沒有派出時，第 15 分補派那一小時（2026-11-27 起；之前 11-26 15:00 那輪沒派出去）。

所有入口共用 workflow concurrency；工作開始後會讀資料庫裡前端來源最新一次提交的成功紀錄，再判斷是否需要收集（2026-12-03 起不讀前端 Git）。同一小時已有成功發布時直接略過；舊時段延遲排隊的外部請求略過，不回填歷史直播數。手動 Run workflow 預設也防重複，需要重新取樣時才勾選 `force`。

**Twitch 每小時第 05 分由 Cloudflare 檢查**（台灣時間，例如 11:05）；第 15、30 分再各看一次，只有那一小時還沒有任何收集、或收集都失敗時才補派（2026-11-26 起；之前 00:05 那次沒派出去，整小時沒有資料）。是否成功看 `collect` 這個 job，不看整個執行：它設了 continue-on-error，收集失敗時執行仍顯示成功（2026-12-03 起）。已經跑完成功的不會再派第二次，正在跑的就等；失敗的要等結束 10 分鐘後才補，一小時最多兩次。統一 Worker 使用單一 Cron `0,5,15,17,30 * * * *`，其他分鐘只處理各自到期的工作，不增加 Twitch 查詢頻率。排程可能延遲，因此資料保存實際收集與量測時間，不將延遲結果標成準點觀測。以 Cloudflare 部署狀態、Actions 的 `cloudflare` 執行名稱及發布 receipt 核對實際結果，不能以手動成功代替定時觸發驗證。

仍可到 Actions → Collect Twitch live data → Run workflow 手動執行。同一時間只允許一個收集／發布工作，不取消正在執行的工作。Steam 對應模組更新的 push 會啟動一次部署驗證收集；此入口與每小時排程使用同一份 workflow、concurrency 與發布回條，不是額外的週期排程。Test standalone collector 的一般 push CI 只跑離線測試，不查 API、不發布資料。

早期 2026-09-29 01:08（台灣）的收集曾因 Helix 呼叫預算耗盡中止，沒有發布。當時跨頁重複分類使停止條件一直不成立；現已改為重新量測重複分類，再判斷門檻，不增加 API 呼叫預算。每次執行在 Actions Summary 顯示候選數、待驗證數、日期實驗及 Helix 呼叫次數。

## 收集與驗證流程

收集前先載入同版本的持續追蹤名單、Steam 清單與 ID 對照。刷新需查詢的 Steam 對照，將上市前 14 天到上市後未滿 30 天的已配對項目加入獨立來源，再執行熱門目錄探索與全部有效追蹤類別的量測。

1. 用 Helix `Get Top Games` 取得依觀眾數排列的分類。這個 API 沒有回傳總觀眾數，也沒有「全新」欄位。
2. 非遊戲分類（Just Chatting、IRL、Special Events、ASMR、Music）依 Twitch 類別 ID 排除，略過 IGDB、直播分頁與追隨數查詢；擁有者不看的 Counter-Strike、Deadlock、Dota 2、Always On、Slots、Art（2026-12-01 起，`NOT_COLLECTED_IDS`）同樣排除，列在 `excluded_games`（`not_collected`）。每頁其餘分類先批次查詢 IGDB 首次發售日期；尚無有效追蹤來源且可判定日期差 **≥ 30 × 24 小時**的遊戲，停止本輪直播分頁與追隨數查詢。尚未收錄、有效直接觀察為沒有「全新」標記的分類也略過量測；已收錄遊戲不因標記消失而退出，Steam 來源依其版本日期持續觀測。
3. IGDB 30 天推算命中，或日期仍未知的分類，逐一查詢 `Get Streams`，跟隨游標翻完直播分頁，以實況主 ID 去重，再計算總觀眾數與中位數。保留總觀眾數 **≥ 7,000** 的候選。
4. 每頁所有符合日期收集條件的分類都會檢查；若該頁至少有一款首次量測，且量測結果全低於門檻，依目錄排名停止往後翻頁。僅包含排除項或跨頁重複項的頁面繼續掃描。此排名式停止條件不能證明所有被略過分類低於門檻，也不能視為同時刻的完整全球普查。
5. 有有效「全新」觀察紀錄的候選列為 `new`；其他候選列為 `pending`。IGDB 篩選不改寫官方觀察狀態；日期與官方觀察有分歧的排除項仍保留雙方證據及對照。
6. 達門檻且有新作線索時加入持續追蹤名單。每輪另外依類別 ID 查詢已收錄遊戲，包含不在熱門目錄、跌破門檻的遊戲。候選與持續追蹤遊戲依 ID 去重後計算篩選指標：先排除當次觀眾 0～9 人的台，再查 ≥10 人頻道的公開追隨總數；恰好 1,000 名追隨者不符合。同一實況主跨遊戲共用快取與本輪查詢結果。

**IGDB 發售日期不能證明 Twitch 的「全新」標記。** 30 天規則僅控制本網站的資料收集範圍。IGDB 失敗、沒有 IGDB ID、日期缺少／失效都維持未知並繼續收集；不把未知當作未命中。每小時仍重新掃描分類與日期，遊戲資料修正後可以重新入列。既有歷史不刪除，不填補停止收集後的空白時段。

### 每次上市各記一段（搶先體驗與正式上市）

搶先體驗（Early Access）是一次上市，大家都能玩；正式上市可能隔一兩年，是另一次上市。Twitch 類別從有人開播就有資料，兩段都在同一個類別裡，所以每次上市各記一段：

- **上市窗口**：每個確切的上市時間都記「上市前 14 天到上市後 30 天」。Steam 來源的上市時間是 Steam 上市日，加上 `data/store_facts.json` 的搶先體驗開始與正式上市時間（`early_access`，內容後端每天查四次 Steam）；Twitch 來源用 IGDB 的首次發售日，以及 IGDB 標成「Early Access」「Full Release」的確切日期。
- **對上 Steam 的 Twitch 新作用 Steam 的上市時間**（2026-12-07 擁有者）：反查已對上唯一一個 Steam 頁（`twitch_steam_discovery.json` 的 `matched`）的遊戲，Twitch 來源改用 Steam 台灣商店的確切上市時間（`release_source: steam_taiwan_store`、`steam_appid`），跟 IGDB 不同時以 Steam 為準，IGDB 的留在 `igdb_release`。Steam 清單裡有的直接用清單的時間；還不在清單上、追蹤中或等上市的，一天查一次 Store Browse（台灣區，每輪最多 10 款，結果記在 `steam_release_check`）。Steam 只有月、季、年或「即將推出」時照舊用 IGDB；原本用 Steam、後來 Steam 沒了確切日期就換回 IGDB。窗口都過的遊戲不查。
- **IGDB 的粗略日期不算上市日**：IGDB 把「2027 年」存成 2027-12-31、把季度存成季底。查詢時一起讀 `release_dates` 的日期格式與狀態，`release_precision` 不是 `day` 的首次發售日不開上市窗口，也不當成網站的上市參考日。
- **達門檻的時段**：Twitch 達 7,000 人、而且不在 Twitch 來源的上市窗口內時（上市前的試玩或封測、等正式上市的搶先體驗遊戲、沒有確切日期的遊戲），從最後一次達標起再記 30 天（`hit_started_at`、`hit_until`）。上市窗口內的達標不延長窗口；上市窗口都過了、也沒有下一次上市的一般遊戲，達標也不再延長。
- **兩次上市中間不記**：窗口都過了，但還有下一次上市（搶先體驗等正式上市、已知但還沒到的上市日、日期不明），狀態是 `expired`，原因為 `awaiting_full_release` 或 `awaiting_launch`，已知下一個窗口時記 `resumes_at`。這些遊戲出現在熱門目錄時會照常量測，達 7,000 人就恢復記錄，不需要新作證據；每輪也重查它們的 IGDB 日期，查到確切上市日就在上市前 14 天自動恢復。
- **狀態原因**：Steam 來源在上市窗口內為 `steam_pre_release`（還沒上市）、`steam_full_release_pending`（搶先體驗中、正式上市前 14 天）或 `steam_recent_release`；Twitch 來源為 `within_release_window`（上市窗口）或 `twitch_viewers`（達門檻的時段）。窗口都過、沒有下一次上市為 `release_window_elapsed`。
- 逐時索引的遊戲另有 `launches`（`early_access`、`full_release` 的台灣日期與來源）與 `tracking_resumes_at`，給前端分開顯示兩次上市。

### 持續追蹤與歷史補回

`data/twitch_tracking.json`（前端儲存庫）保存首次收錄、收錄依據、最後觀測與各來源期限。Twitch 熱門新作入口須同時達觀眾門檻及有新作證據：有效官方全新觀測、Twitch 日期推算命中或 IGDB 30 天命中；只有人氣、沒有新作證據的未知候選不會自動加入。Steam 入口使用既有公開清單、確認的 ID 對照與 Steam 該版本上市日，從上市前 14 天到上市後未滿 30 天加入，不受 Twitch 觀眾門檻或 IGDB 全球首發日期影響。上市前的來源標為 `steam_pre_release`，到上市時刻改為 `steam_recent_release`；只靠上市前 Steam 來源追蹤的類別照常記錄總觀眾數與開台數，但不查追隨數（不產生篩選中位數），把每小時的追隨數查詢預算留給已上市的遊戲。上市日延後到 14 天以外時，來源暫停（`steam_not_released`），回到 14 天內再恢復，首次收錄紀錄不變。

每款類別的 `tracking_sources` 分別保存 `twitch_new` 與 `steam:<appid>`，任一來源有效便保留觀測。Twitch 來源沿用其發售資料；Steam 來源優先採 Steam 已保存的 UTC 精確時間，依台灣上市日核對，缺少精確時間時採確切台灣日期的零時。Steam 補充資訊的 `release_time_basis` 分別標示 `exact_utc` 或 `taipei_date_midnight`，避免將日期備援解讀成精確發售時刻。已經 Steam 後端正式接受的 Twitch 來源若保存完整台灣商店日期權威證據、商品／成人內容／Followers 驗證，則沿用該台灣顯示日零時，標示 `steam_taiwan_store_date_authoritative` 並保留原 UTC 日期衝突診斷。其餘日期衝突、模糊日期與上市前超過 14 天的 Steam 項目仍不加入觀測。來源到期後保留紀錄，不刪除歷史。

### Steam 與 Twitch 對照

Twitch 新作也會反向補漏 Steam 清單。已正式收錄的 `twitch_new` 遊戲經 Helix 類別 ID → IGDB ID → Steam 外部 AppID 確認後，寫入 `data/twitch_steam_discovery.json`；Steam 主後端每小時讀取這份持久佇列，完成官方商品、台灣日期、成人內容與真實 Followers 核對後加入主資料並送內容補充。此來源不要求 Steam Followers ≥5,000；原有 Steam 搜尋門檻維持。僅 Steam 來源的遊戲不回流成 Twitch 新作收錄，沒有新作證據的熱門候選也不觸發此入口。

Helix 暫缺 IGDB ID 時，反向查詢可改用 IGDB 官方 Twitch 外部來源的精確類別 UID；只接受唯一 IGDB 身分，且須符合現有收錄紀錄中的 IGDB 候選。若 Steam 外部連結尚未補齊，另查同一 IGDB 遊戲的官方 website ID 與 `website.game`，只接受唯一 Steam AppID，再以無 Key 的台灣 Steam appdetails 驗證商品、中文名稱及官方內容描述分類。這份 `related_steam_identity` 獨立提供名稱和商店連結，不偽造外部連結、不新增月曆或 Steam 近期上市資格，也不把重製升級日期覆寫成原商品上市日期。

兩條身分查詢沿用既有收集排程，完成的結果快取 24 小時。新版查詢政策會讓舊的待確認或無連結紀錄立即重試一次；website／Steam 暫時失敗則在下一次既有收集重試，保留同一 IGDB 身分的已驗證證據。成功查到身分衝突時會移除舊連結。发布合併以各自的完成查詢時間保護獨立證據，不以新的量測時間覆寫它。

沒有 IGDB Steam 連結只表示待確認，每 24 小時補查；API 故障保留已確認資料，不能宣稱遊戲沒有 Steam 版本。逆向佇列與逐時資料一起發布，入列證據與首次發現時間保留。Steam 收錄狀態以主後端匯入結果及前端實際發布為準，找到 AppID 不表示内容已補齊。

Twitch 才收錄、網站沒有 Steam 頁的遊戲，簡易遊戲頁的 IGDB 資料（`data/twitch_profiles.json`，每輪收集後重查）另記 IGDB 列的所有 Steam 商品（`steam_appids`，2026-12-08 起；之前抓的沒有這欄＝不知道，不是沒有）。官網與商店連結每種商店只留一個，看不出 IGDB 列了幾個 Steam 頁，所以另外記。只列一個的，內容後端拿去核對是不是同一款（名稱、成人內容、類型是遊戲），通過的做成 Steam 版遊戲頁（擁有者的「34 款」）。

從 Steam AppID 查 IGDB `external_games` 的 Steam 外部 ID，再以 IGDB game ID 批次查 Helix `Get Games`，得到 Twitch 類別 ID。Steam 外部來源 ID 由 `external_game_sources` 查詢，不沿用已棄用的 `category` 寫法。匹配成功的 ID 快取；未找到或多個候選分別保存待配對狀態，按重試期限補查，不將名稱相似當作確認配對。

`data/twitch_steam_mapping.json` 保存 ID 對照、配對依據與 Steam 補充資訊。名稱、TAG、關注度、Steam 商店連結及上市資訊可補充至 Twitch 觀測；圖片始終使用 Twitch `box_art_url`。尚未找到 Twitch 類別的 Steam 遊戲保持待配對，未量測人數為空值。Twitch 類別數據涵蓋該類別的直播，不表示每位主播使用 Steam 版；對應也不代表已確認官方「全新」標記。

當已確認的反向 Steam 身分後來加入公開清單，收集器會驗證同一款目前有效的 Twitch 收錄與 IGDB／Steam 外部 ID 鏈，直接沿用至名稱對照，不重新查詢已知鏈。中文名稱與商品資訊不受 Steam 近期上市 30 天入口限制；超過 30 天仍可替有效 Twitch 新作顯示名稱，但不延長 Steam 近期來源。相衝突的已確認身分、多個反向候選及較新的正式配對判定不會被快取覆寫。

收錄後依「每次上市各記一段」的規則保留（見下一節）。暫時無法查日期時沿用已確認的發售日判斷退出。非遊戲分類仍排除。只有直播分頁完整且實際查無開台時，當輪總觀眾與開台數才記 0；查詢失敗或未量測時保留缺測。

排程收集前先從資料庫裡前端來源的同一份快照讀追蹤名單、Steam 公開清單、ID 對照及逆向佇列。任何一份缺少、讀取失敗或格式損毀時停止收集，不用空資料覆蓋既有收錄。追蹤狀態、對照、latest、逐時歷史及成功紀錄一同發布；遇到並行更新保留來源聯集、較新的狀態及最早的收錄依據。

### 直接觀察紀錄

`data/twitch_category_verification.json` 保存直接在 Twitch 目錄看見的標記結果。每筆包含 `status`、`observed_at`、`expires_at`、`source` 與 `source_url`，有效期最多 24 小時，過期即回到待驗證。

目前種子資料來自 **台灣時間 2026-09-29 00:11:31** 的目錄觀察：30 個分類，其中 6 個有「全新」標記、24 個沒有；僅代表當時實際載入的分類，並非完整目錄。種子資料在 **2026-09-30 00:11:31** 到期。

**目前沒有自動刷新這份標記紀錄的來源。** Twitch 網頁分頁實驗遇到 integrity check，未完成 7,000 人門檻的目錄掃描；本收集器不依賴該網頁爬取。後續可直接核對待驗證候選，在確認卡片標記後更新觀察紀錄；不能把未載入、查不到或缺少資料填成 `not_new`。`new` 與 `not_new` 都必須有直接觀察來源，不接受永久標記。

### Twitch 14 天實驗與 IGDB 30 天收集篩選

採用 [Glance 的實作條件](https://github.com/glanceapp/glance/blob/372466c6d75318670dc66e4e452179350fc50c97/internal/glance/widget-twitch-top-games.go)：`評估時間 − 發售時間 < 14 × 24 小時`。滿 14 天不符合；未來日期也符合，但另標記 `release_phase: upcoming`，不顯示成已上市。

Twitch 原始日期實驗保留上述 14 天條件。IGDB 另改為 `評估時間 − 首次發售時間 < 30 × 24 小時`；恰好滿 30 天即未命中，未來日期仍命中。每筆推算及每種來源的報告均保存 `window_days` 與 `rule`，舊的 14 天歷史保持原樣。

本版隨每次排程或手動收集產生 `newness_experiment`，並在每款遊戲的 `release_experiment` 中保留兩條獨立結果：

| 來源 | 日期 | 可用狀況 |
|---|---|---|
| `twitch_original_release_date` | Twitch 的 `originalReleaseDate` | 目前缺資料；需有來源、擷取時間的既有回應或第三方資料集匯出 |
| `igdb_first_release_date` | 官方 IGDB API 的 `first_release_date` | 沿用現有 Twitch 憑證批次查詢，獨立的 30 天推算及收集篩選，不補成 Twitch 原始日期 |

`predicted_new` 為 `true` / `false` / `null`；缺資料、日期不合法、擷取時間在未來，或資料擷取超過 24 小時，都回傳未知 `null`。所有推算都標記 `confirms_twitch_new_badge: false`，不改寫 `verification`。未由有效追蹤來源保留的分類，IGDB 有效 `false` 會將其列入 `excluded_games`，原因為 `igdb_release_outside_window`，附上日期證據、30 天窗口與完整推算。因為已略過直播查詢，其 `metrics_collected` 為 `false`、`viewer_threshold_met` 為 `null`，不能稱它已達 7,000 人，也不將未量測人數填 0。有效 Steam 來源不因 IGDB 全球首發日期較早而停止收集。`top_games` 僅包含仍在收集範圍且達觀眾門檻、官方觀察為 `new` 的候選。

`newness_experiment` 列出每種來源可判定／未知的候選數及排除項數、推算 NEW 的遊戲 ID、尚未上市 ID，以及與有效官方觀察的 `reference_checks`。對照使用**官方標記當時**的時間及該來源窗口計算；若日期資料是在較晚時間取得，會標示 `retrospective`，不能解讀成官方規則已驗證。IGDB 與 Twitch 日期的對照分開計數，不能把兩個來源當成兩款遊戲。`coverage.excluded_by_igdb_date_count` 紀錄本輪因日期未命中而跳過量測的分類數；`igdb_categories_evaluated`／`igdb_categories_unknown` 包含已查日期但最後未達觀眾門檻的分類。

#### 匯入 Twitch 原始日期

`data/twitch_release_dates.json` 目前為空，刻意保留缺資料的真實狀態。匯入器只處理已保存的 JSON，不連線抓取 Twitch，不啟用代理或私有 GraphQL 呼叫。支援回應本文的 `data.directoriesWithTags.edges[].node`／`data.game`，以及包含 `categoryId`、`originalReleaseDate`、`scrapedAt` 的第三方資料集陣列。IGDB 的 `first_release_date` 不會被此匯入器接受。

```bash
python -m scripts.import_twitch_release_dates saved-response.json \
  --source-name "Twitch response export" \
  --source-url https://www.twitch.tv/directory \
  --observed-at 2026-09-29T12:00:00Z
```

`--observed-at` 必須改成實際擷取時間，不能用匯入時間。第三方每筆已有 `scrapedAt` 時可以省略。來源網址只記公開網址，不含查詢字串；匯入器只保存日期與來源欄位。重複 ID 只接受較新紀錄，同一時間有衝突日期則拒絕。匯入資料提交到 Repo 後，下次排程或手動 workflow 即會使用。

**實際資料取得仍未完成：** 本版能自動做 IGDB 試算；沒有 Twitch 日期匯出時，Twitch 日期實驗的可判定數會是 0。不能把離線測試通過、IGDB 試算完成或先前 6 筆標記觀察，說成已完成官方 NEW 自動確認。

## 指標定義與範圍

| 欄位 | 意義 |
|---|---|
| `viewer_count` | 同一分類所有取得的直播台觀眾數總和 |
| `streamer_count` | 以 `user_id` 去重後的直播實況主人數，包含 0 觀眾台 |
| `median_viewer_count` | 所有這些台的觀眾數排序後的中位數；偶數台取中央兩個值的平均，並非全部台的平均觀眾數 |
| `filtered_audience.median_viewer_count` | 追隨者 >1,000 且觀眾 ≥10 的台之中位數；追隨資料不完整或合格樣本為零時為 `null` |
| `filtered_audience.eligible_streamer_count` / `eligible_viewer_count` | 已確認符合條件的台數／其觀眾數總和；`partial` 時僅為已知部分 |
| `filtered_audience.up_to_10000_followers` | 上一列的台裡，追隨者 ≤10,000 的那些（中小型的台）：`[台數, 觀眾數總和]`。沒有任何合格台時不存；有合格台卻沒有這一欄，是 2026-12 開始記之前的時段，補不回來 |
| `filtered_audience.excluded_low_viewer_count` | 當次觀眾 0～9 人，先行排除、不查追隨數的台數 |
| `filtered_audience.excluded_low_follower_count` | 當次觀眾 ≥10，但追隨者 ≤1,000 的台數 |
| `filtered_audience.unknown_follower_count` / `status` | 當次觀眾 ≥10 但追隨數未知的台數；有未知即為 `partial`，否則 `complete` |
| `verification.status` | `new`：有效的全新觀察；`pending`：尚未確認或觀察已過期 |
| `measurement_started_at` / `measurement_finished_at` | 該分類的分頁量測期間 |

每個候選都翻完直播分頁，沒有只取前 100 台。但直播人數與分類排序會在分頁期間變動；去重無法保證找回期間漏過的直播，因此不能稱為同一瞬間的完整普查。

### 追隨門檻與缺值處理

7,000 人入選門檻、全體總觀眾及全體開台數仍採完整分類的量測，新的中位數獨立存於 `filtered_audience`，規則版本為 `followers_gt_1000_viewers_gte_10_v1`。四種台數（合格、低觀眾、低追隨、未知）相加等於原始開台數。只要存在追隨數未知的待判定台，就不提供篩選中位數，避免優先查大台或預算耗盡產生偏差。查不到追隨數不代表 0，也不沿用過期值；全數排除時中位數顯示空值。

使用 Helix `GET channels/followers?broadcaster_id=...` 的公開 `total`，沿用既有 app access token，不查付費訂閱數、不取得追隨者名單、不使用 `user_id` 查詢條件。401／403 授權不符、429 限流時立即停止本輪補充；其他連續 3 次失敗也停止。失敗維持未知，完整的基礎量測仍可發布。

成功查得的追隨總數保存在資料庫（本 repo 來源的 `data/twitch_followers_cache.json`，不進 Git、不上網站），以實際查詢時間判斷 24 小時有效期。快取只含頻道 ID、`total` 及 `observed_at`，只保存有效成功結果；未知與失敗不持久化、超過 24 小時或未來時間的資料不使用。每輪開始時讀取，保存時與資料庫裡較新的結果合併。資料庫忙（另一個工作握著資料庫的鎖超過 180 秒，例如每日備份）時不讓整輪失敗：讀不到就從空快取開始、全部重查；存不進就略過，那一輪不再每 50 筆存一次，最後再試一次（2026-12-03 起）。其他資料庫錯誤（沒有授權、讀不到來源、內容損毀）仍讓整輪停止，不改用空快取。此快取不是前端公開資料，也不保存原始直播名單或追隨者身分。

**預設不再限制追隨數每輪 1,000 次／300 秒。** 收集器先完成官方 NEW，再處理日期實驗有新作線索的候選，最後查其他達標候選；在同一輪持續補查，正常情況查完整再發布。仍沿用請求間隔及 24 小時快取，不以無節制併發增加 API 負擔。

整輪收集共用 `--max-collection-seconds 1500`（25 分鐘）的軟期限，從開始收集即計時，包含分類／直播掃描、輔助日期和追隨數查詢；不是追隨查詢另加 25 分鐘。GitHub 工作有 40 分鐘硬逾時，差額留給安裝及發布。若基礎分類尚未查完整就到期限，保留前端上一版、不發布不完整的總數；若基礎資料完整但追隨查詢遇到期限、限流或錯誤，發布時會明確保存 `partial`／`null`，不宣稱完整中位數。可選的 `--followers-max-calls`／`--followers-max-seconds` 僅供手動診斷，正式排程不設定。

`coverage.filtered_audience` 紀錄快取命中、API 查詢、失敗、完整／未完整分類與停止原因。`helix_calls_excluding_retries` 包含此次補充查詢；原分類掃描次數另列於 `census_helix_calls_excluding_retries`。未完成的查詢不會在工作結束後於背景繼續；下次執行會使用有效快取收集當時的直播資料，不倒填舊時段中位數。

分類探索會在目錄結束，或**整頁已量測分類都低於門檻，且至少量測一個本次新出現分類**時停止。跨頁重複分類重新量測；如果仍達標就繼續，若整頁都是已排除或重複分類也繼續。候選依 ID 去重，重複量測採較新的結果。這是利用 API 排名縮小探索範圍的策略，不保證掃描期間任何時刻曾超過門檻的遊戲都被捕捉；JSON 會記錄 `stop_reason`、`all_categories_enumerated` 與重複量測次數。

若達到分類頁數、直播頁數、API 呼叫上限，或發生 API 錯誤、重複游標與無效資料，會中止發布，保留前端上一版。IGDB 僅為輔助資訊，其失敗不會阻止人數資料發布。

Helix 的直播語言不等於主播所在地。目前提供 `language_streamers`，**不將中文直播當成台灣，也不推算亞洲地區**。

## 輸出與歷史

| 前端路徑 | 內容 |
|---|---|
| `data/twitch_live.json` | 最新 schema v2 候選、驗證狀態與收集範圍 |
| `data/twitch_tracking.json` | 持續追蹤狀態、首次收錄依據與最後觀測；退出後仍保留紀錄 |
| `data/twitch_steam_mapping.json` | Steam／IGDB／Twitch ID 對照、Steam 補充資訊與待配對狀態 |
| `data/twitch_history/YYYY-MM-DD.json` | 以台灣日期分檔、以 UTC 小時為索引的人數歷史；網站只保留最新 3 個台灣日期，更早的完整原始檔在 Releases 草稿 `twitch-history-YYYY-MM`（只有能寫入這個 repo 的帳號看得到，不要按 Publish） |
| `data/twitch_history_close/YYYY-MM-DD.json` | 當天最後一個有效小時的完整快照，供開台選題重播過去日期 |
| `data/twitch_collection_status.json` | 與 latest/history 同 commit 發布的小型成功紀錄，供外部監控及防重複檢查 |

舊 Twitch 頁 24 小時圖表用的 `data/twitch_history_compact/` 已拿掉：舊頁 11-29 併入開台選題後沒有頁面讀，2026-12-01 起不再寫，最後一個檔 2026-12-04 00:05 離開資料庫，之後程式也不再處理這個目錄。

新版 workflow 輸出 `collection_schedule`：`target_slot` 為要求收集的 UTC 小時，另保存 `trigger_source`、GitHub `run_id` 與 `run_attempt`。歷史小時與 `observed_slot` 採**實際開始收集時間**；`generated_at`／receipt 的 `completed_at` 是完成時間，每個遊戲仍保留自己的分頁量測起訖。跨小時完成不代表下一小時的觀察，延遲也不會偽裝成過去的量測。既有未帶此 metadata 的舊歷史保持原樣，不自動改寫日期或倒填缺口。

成功紀錄的 `collection_complete` 代表基礎分類量測完整且已提交到資料庫的前端來源，不代表每個分類的追隨者查詢都完整，也不代表 GitHub Pages 已完成部署。低優先分類 `filtered_audience` 仍有缺值時，監控不會因此無限重跑；Pages 部署有獨立的 Actions 紀錄。

`candidate_games` 包含當輪達標且未被排除的候選；`tracked_games` 包含已收錄且仍在追蹤期限內的遊戲，不受當輪 7,000 人限制。兩者以 ID 去重，歷史保存其實際量測。`top_games` 僅代表有效官方全新觀測，不用它決定已收錄遊戲的存續；`pending_verification` 保存待查 ID；`excluded_games` 記錄預先排除的分類。排除項目未量測，不能解讀為也達到 7,000 人。

歷史保存候選與持續追蹤遊戲的三項指標、量測時間及**當次**驗證狀態，不會事後把過去的 `pending` 改寫成已確認。同一小時重跑只接受較新的結果，跨小時保留；較晚完成的舊資料不會倒退最新檔。未出現在某小時的遊戲不會填 0；舊版可能低於門檻而漏列，新版保留已收錄遊戲並持續量測。

新歷史另外保存當次 `filtered_audience`（規則、樣本台數、完整性與中位數）。舊歷史沒有頻道層級資料，無法回頭套用新門檻；舊中位數不會補成新指標。查詢未補齊的時段保留 `partial` 與 `null`，不以較晚的追隨數重算或倒填。

**歷史持續累積，不刪除任何一小時。** 2026-11-16 起（擁有者同意），完整原始日檔在網站上只保留最新 3 個台灣日期：`archive-twitch-history.yml` 每天先把更早的日檔壓縮上傳到本 repo 的月份 Release 草稿（擁有者 2026-12-22 決定不公開；`twitch-history-YYYY-MM`，`twitch-history-manifest.json` 記錄原始 JSON 的 SHA-256，上傳後下載回來驗證），再從資料庫移除「網站檔案與封存雜湊相同、封存檔再次驗證通過、且收盤檔存在」的日期；任一條件不符就保留並列在報告。長期趨勢由 `twitch_series` 保存，過去日期的開台選題由收盤檔重播。`twitch_series/<遊戲>/<月>.json` 旁另有 `<月>-heat.json`：只留開台選題頁熱度判斷會讀的欄位（收集時間、全球兩項總數、中文區兩項總數、最大台觀眾與量測方式），約月檔的五分之一；每次投影都從月檔重新產生（舊月份也會補齊），頁面讀不到時改讀月檔，詳細頁照舊讀月檔。兩種小檔由原始每日檔衍生、與原始檔同一個 commit 發布，原始檔仍是唯一依據。需要更早的原始檔（例如 `scripts/recover_twitch_tracking.py`）時，從 Release 下載解壓即可。每個小時保留最新一次成功快照，包括當時的候選、官方驗證狀態與兩種日期推算；新進榜及之後不再入列的遊戲，其已保存紀錄均保留。收集失敗的時段保持缺測，不複製上一筆也不補零。前端實驗頁目前查看最近 24 小時，並不代表只保存 24 小時。

Workflow artifact 的 `retention-days: 2` 僅是尚待發布結果的短期備份；已提交到資料庫的每日歷史不受該期限影響。現有舊版取樣不會補寫為 schema v2 的完整量測，中位數與新作判斷從新版成功收集後開始累積。

發布時讀資料庫裡前端來源的最新快照，只提交上述 Twitch 路徑；遇到其他後端同時寫入時，以最新快照重新合併，最多重試 5 次；資料庫忙時同一份結果再發布，最多共 3 次（約等 9 分鐘）。2026-12-03 起不 clone、不 push 前端 Git，也不需要前端的寫入 Token；網站由前端每小時的部署從資料庫帶出。未成功發布的結果不冒充已更新。

## Secrets

位置：Settings → Secrets and variables → Actions → Repository secrets。

| Secret | 用途 |
|---|---|
| `TWITCH_CLIENT_ID` | Twitch 應用程式 Client ID；IGDB 查詢沿用同一應用程式 |
| `TWITCH_CLIENT_SECRET` | 取得 Twitch app access token |
| `TURSO_DATABASE_URL` | 資料庫位址；讀輸入、寫發布結果與追隨數快取 |
| `TURSO_AUTH_TOKEN` | 資料庫的讀寫 Token |

Python 收集工作使用上述四個 Secrets；2026-12-03 起不再使用 `FRONTEND_REPO_TOKEN`。Cloudflare Worker 額外需要其自身的 `GITHUB_ACTIONS_TOKEN` Secret，限定 Twitch 後端、Steam 主後端、內容後端及前端四個 Repo，Actions: Read and write；不可把此值放入程式或公開變數。修改既有 Token 權限不會更換 Token 值；只有新建或重新產生 Token 才須替換 Cloudflare Secret。Twitch 與資料庫憑證留在 GitHub。IGDB 無法使用時仍可收集 Twitch 指標。

缺少收集或發布憑證時 workflow 明確失敗，不宣稱已更新。收集成功後先保存 2 天的 JSON artifact；若發布失敗，最新資料與成功紀錄不前進，可據實辨識尚未完成。

## 本機使用

需 Python 3.12。在環境中設定 `TWITCH_CLIENT_ID`、`TWITCH_CLIENT_SECRET`；`.env.example` 只列名稱，程式不會自動讀取 `.env`。

```bash
python -m pip install -r requirements-dev.txt
python -m pytest -q
python -m scripts.update_twitch --min-viewers 7000 --output output/twitch_live.json
```

上例為獨立診斷，不帶已發布名單。追隨數快取在資料庫，本機沒有資料庫憑證時加 `--no-filtered-audience`。要測試完整持續追蹤與 Steam 對照，先設定 `TURSO_DATABASE_URL`、`TURSO_AUTH_TOKEN`，再載入同一份快照的輸入：

```bash
python -m scripts.load_twitch_tracking
python -m scripts.update_twitch --tracking-state output/twitch_tracking_input.json \
  --steam-catalog output/steam_catalog_input.json \
  --steam-mapping output/twitch_steam_mapping_input.json \
  --output output/twitch_live.json
```

若只需將最新公開 Steam 名稱補到已有 Twitch 觀測，可在一致版本的前端本機副本執行：

```bash
python -m scripts.reconcile_steam_metadata --frontend-dir /path/to/frontend --dry-run
python -m scripts.reconcile_steam_metadata --frontend-dir /path/to/frontend
```

此命令不建立 API client，也不讀憑證；僅沿用正式確認的身分鏈。它更新 latest、追蹤名單與 ID 對照的 Steam metadata，保留原 Twitch 名稱、實際量測時間、觀眾數、排程紀錄、逐時歷史與收集成功 receipt。新加入的 Steam 近期來源若尚未量測，只建立名單項目，等待既有收集流程取得真實數值。

| 參數 | 預設 | 用途 |
|---|---|---|
| `--min-viewers` | `7000` | 候選總觀眾數門檻，包含恰好達標 |
| `--max-category-pages` | `5` | 分類頁上限，每頁最多 100 類 |
| `--max-stream-pages` | `150` | 每類直播分頁上限，每頁最多 100 台 |
| `--max-api-calls` | `1200` | 基礎分類／直播掃描的 Helix 邏輯呼叫上限，不含 OAuth、重試、IGDB 與獨立追隨查詢 |
| `--max-collection-seconds` | `1500` | 整輪收集共用軟期限，預留工作保存／發布時間 |
| `--verification-registry` | 專案的驗證 JSON | 直接觀察紀錄檔 |
| `--tracking-state` | 未指定為獨立首次探索 | 持續追蹤名單 JSON；正式排程必須先取得已發布的狀態 |
| `--steam-catalog` | 未指定 | 與名單同版本的公開 Steam 清單；正式排程必填 |
| `--steam-mapping` | 未指定 | 與名單同版本的 ID 對照；首次部署為空表，正式排程必填 |
| `--release-dates` | `data/twitch_release_dates.json` | 有來源與擷取時間的 Twitch 原始發售日期匯入檔 |
| `--no-release-hints` | 不啟用 | 加上此旗標即可略過 IGDB 及其 30 天收集篩選 |
| `--followers-max-calls` | 不限制 | 可選診斷限制；設 0 只使用有效快取，正式排程不設定 |
| `--followers-max-seconds` | 不另設限制 | 可選診斷限制；平常只受整輪收集期限約束 |
| `--no-filtered-audience` | 不啟用 | CLI 預設計算篩選指標；加上此旗標可略過，原指標不變 |

`bash scripts/publish_frontend.sh output/twitch_live.json` 會直接寫入正式資料庫，需要 `TURSO_DATABASE_URL`、`TURSO_AUTH_TOKEN`；平常只由 workflow 執行。

## 一次性 IGDB hypes 測試

Actions 的 **Probe IGDB hypes** 可讀取單款遊戲的原始 `hypes`，預設為 Fire Emblem: Fortune’s Weave（IGDB `366896`）。第一次部署及修改此測試程式時會查詢一次，之後可從 **Run workflow** 手動指定 IGDB ID。它沿用 `TWITCH_CLIENT_ID`／`TWITCH_CLIENT_SECRET`，不需要前端發布 Token。

```bash
python -m scripts.probe_igdb_hypes --game-id 366896 --output output/igdb_hypes.json
```

結果顯示於執行摘要，並保存為 `igdb-hypes-result` artifact。JSON 包含實際查詢時間、名稱、平台、平台別發售資料與原始關注數。`hypes` 缺值為 `null`／`missing`，明確查得 `0` 才顯示零；API 或身分驗證失敗則執行失敗，不產生假數值。這是 IGDB 發售前關注指標，不是滿分 100 的評分。

此測試沒有週期排程，不收集 Twitch 直播／Followers，也不修改正式觀測、Nintendo 月曆或前端資料。所有憑證只在 runner 的環境中使用，不寫入輸出。

## 來源

原始 Twitch 客戶端拆自 `danielet087/game-trend-radar-backend` 的 `86ff4fa9d15aa8c8b9756a102b5ea810241a1de6`；目前命令列改用新的候選流程，舊統計 helper 只保留相容性。未搬移舊 Repo 的 Secrets 或 Actions 紀錄。

- [Twitch Helix API：Get Top Games、Get Streams](https://dev.twitch.tv/docs/api/reference)
- [Twitch Helix API：Get Channel Followers（公開總數與授權差異）](https://dev.twitch.tv/docs/api/reference/#get-channel-followers)
- [IGDB API：認證與遊戲發售資料](https://api-docs.igdb.com/)
- [Glance：14 天條件的開源實作](https://github.com/glanceapp/glance/blob/372466c6d75318670dc66e4e452179350fc50c97/internal/glance/widget-twitch-top-games.go)
- [GitHub Actions Secrets](https://docs.github.com/en/actions/how-tos/write-workflows/choose-what-workflows-do/use-secrets)

# Twitch 語言區域

每輪先用 Twitch 類別收集全球數字，再按已選定的遊戲 ID 查詢 `zh`、`zh-hk` 及本輪觀察到的中文區域碼。每批最多 100 款。中文結果寫入 `audience_regions.zh`，並保存量測起訖與 `helix_language_filter` 來源。兩區的量測時間可能不同。

中文區總觀眾與開台數涵蓋該區所有頻道；篩選中位數沿用 Followers > 1,000、觀眾 ≥ 10、追隨數 24 小時有效的規則。兩個母體共用追隨數查詢；非中文頻道追隨數未知不影響完整中文母體的中位數。主播跨頁重複時，以原有去重結果的最後直播語言為準。

每日歷史、單款月資料與歷史索引一併保存中文量測。查詢完成且沒有中文頻道時記為 0 人／0 台，中位數為空值。中文查詢中斷時，該批中文資料留空。台灣時間 19:00–23:59 的中文補掃用於發掘新作，入選依據採正式中文量測。

