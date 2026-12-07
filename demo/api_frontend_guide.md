# SmartChair 後端 API 串接說明（給 Android／Flutter 前端）

> 2026-10-31 版（新增頭像上傳、健康花園每日任務、完成紀錄），**取代先前的 `api_reply_frontend_1018.md` 與 `api_update_frontend_1023.md`，只看這份即可**。
> 內容都是實際打 API 驗證過的。全部端點一覽見 [api_endpoints.md](api_endpoints.md)。
> **網頁版（`zhen` 分支）與 iOS（iOS-smart-chair）是兩份程式，以下修改兩邊都要做。**

- 網址：`https://sandbar-badass-subfloor.ngrok-free.dev/api`
- Header：`Content-Type: application/json`、`ngrok-skip-browser-warning: true`
- 需要登入的 API：`Authorization: Token <token>`（**只接受 `Token`，用 `Bearer` 會 401**）

---

## ⚠️ 先改這 4 件事（不改功能會出錯）

1. **不要呼叫 `GET /notification/pending`**：那是給椅子硬體用的，每呼叫一次就會把通知標成「已送出」（第二次就拿不到）。通知頁只用 `GET /notification/history`。兩份程式的 `api_service.dart` 目前都在 history 沒資料時改呼叫 pending，請拿掉。
2. **`GET /me` 直接回傳使用者物件**，不是包在 `user` 裡。之前「回傳 null」多半是去讀了 `response.user`。
3. **後端沒有 `score` 欄位**；時間欄位一律叫 `timestamp`（ISO 8601），沒有 `created_at`。
4. **AI 建議改用非同步流程**（見第三節），舊的 `POST /agent` 之後會移除。

---

## 一、帳號

| API | 必填 | 成功 | 備註 |
|---|---|---|---|
| `GET /users/exists?username=` | — | 200 `{"exists": bool}` | |
| `POST /register` | username、password（≥6） | **201** | email、height（50–250）、weight（20–300）選填；**不能帶其他欄位**（會 400） |
| `POST /login` | username、password | 200 | 帳號不存在 404、密碼錯 401 |
| `GET /me` | — | 200 使用者物件 | |
| `PATCH /me/update` | 皆選填 | 200 使用者物件 | height、weight、email、display_name、avatar_url |
| `POST /me/avatar` | avatar_url | 200 使用者物件 | 存網址，不是上傳圖片 |
| `POST /me/avatar/upload` | file（multipart） | 200 | **上傳頭像圖片**，見下方 |
| `POST /auth/change-password` | current_password、new_password（≥6） | 200 | 目前密碼錯 401 |
| `POST /me/delete` | password | **204**（沒有內容） | **刪除帳號**；密碼錯 401（`error_code: INVALID_PASSWORD`）。成功後 Token 立即失效，前端要清掉 Token 回登入頁。正在使用椅子會自動離座 |
| `POST /auth/forgot-password/request` | username、email | 200 | 寄 6 碼驗證碼，10 分鐘有效 |
| `POST /auth/forgot-password/verify` | username、code（6 碼字串）、new_password | 200 | 驗證碼錯誤或過期 400 |

登入／註冊成功的回應：`{"success": true, "token": "...", "user": {"id", "username", "email", "display_name", "avatar_url", "height", "weight"}}`

### 上傳頭像 `POST /me/avatar/upload`（10/31 新增）

- `Content-Type: multipart/form-data`（不要自己設定，讓套件自動帶 boundary），欄位名稱 **`file`**
- 不要轉成 base64；`/me/avatar` 也不接受 `data:image/...`
- 只收 PNG、JPG、JPEG，**以圖片實際內容判斷**（改副檔名沒用），最大 5 MB
- 後端會縮成最長邊 512 px 並重新存檔（去掉照片的 EXIF／GPS），回傳的網址每次都不同，舊圖會刪除

成功 200：
```json
{ "success": true,
  "avatar_url": "https://sandbar-badass-subfloor.ngrok-free.dev/media/avatars/3f9c...e1.png",
  "user": { "id": 1, "username": "dpz", "email": "...", "display_name": "...",
            "avatar_url": "https://.../media/avatars/3f9c...e1.png", "height": 170, "weight": 60 } }
```
失敗 400：`{"success": false, "message": "只支援 PNG、JPG、JPEG 圖片"}`、`"圖片大小不能超過 5MB"`、`"請以 multipart/form-data 上傳，欄位名稱為 file"`；沒登入 401。之後 `GET /me` 會回傳新的 `avatar_url`。

> ✅ 網頁版已實測（10/31）：上傳後用 `avatar_url` 直接顯示正常，沒有被 ngrok 警告頁擋住，不需要特別處理。

---

## 二、椅子：入座、校正、目前坐姿

### 1. 入座 `POST /chair/checkin`

```json
{ "device_id": "chair_A1B2C3" }
```
- `device_id`：椅子的編號（`chair_` ＋ 6 碼），**請讓使用者選擇或掃描後帶上**（見「入座選椅子」）。暫時不帶也可以，後端會當成目前唯一那張實體椅子
- 同一張椅子原本坐的人、以及自己原本坐的其他椅子，都會自動結束（一張椅子一人、一人一張椅子）
- 回應：`{"status": "checked_in", "username": "...", "device_id": "...", "calibrated": true}`
- **`calibrated` 為 `false` 時，每次入座都要跳出校正提示**（例如「花 5 秒校正坐姿？」，可以選「稍後」），直到使用者完成校正為止；為 `true` 就不用再提示

#### 入座選椅子（11/14 新增需求，網頁版與 iOS 都要做）

椅子換成新韌體後，每張椅子用自己的編號送資料（例如 `chair_A1B2C3`），**入座時沒帶對編號，坐姿資料就不會記到使用者名下**。目前只有一張實體椅子，後端暫時會把「沒帶編號」當成那張椅子；有第二張椅子之後就一定要帶。

1. 入座前讓使用者選椅子：呼叫 `GET /chairs`，列出 `online` 為 `true` 的椅子，已經有人坐的（`active` 為 true；舊寫法判斷 `username` 不是 null 也可以）標示「使用中」
2. 入座：`POST /chair/checkin`，body 帶 `{"device_id": "使用者選的編號"}`
3. 記住上次坐的椅子，下次預設選它（存在本機即可）
4. 入座失敗（4xx）時顯示回應的 `error` 訊息，讓使用者重選
5. （選做）掃描椅子上的 QR code，內容就是椅子編號，掃到後直接入座

### 2. 校正（只要做一次，換椅子也通用）

校正結果記在使用者身上，之後坐任何一張椅子都會自動套用，椅子的震動判斷也會變成個人化。

**流程**（由椅子取樣 5 秒計算；椅子沒回應時後端會自動改用自己的資料計算）：

1. 畫面顯示「請坐正、保持不動」，使用者按「開始校正」
2. `POST /chair/calibration`（無 body）→ 立即回 **202**：
   ```json
   { "request_id": "...", "status": "running", "duration_s": 5, "timeout_s": 10 }
   ```
3. 顯示 5 秒倒數，期間**每秒** `GET /chair/calibration` 一次：

| `status` | App 要做什麼 |
|---|---|
| `running` | 繼續倒數／等待（最多約 10 秒） |
| `done` | 顯示「校正完成」，停止查詢；`calibration` 內有 `neutral_x`、`neutral_y`、`method` |
| `failed` | 顯示 `message`（中文原因），讓使用者重試，停止查詢 |

失敗原因 `reason`：`no_occupancy`（沒坐在椅子上）、`unstable`（校正時有移動）、`no_data`（椅子沒連線）。沒入座就呼叫會回 400 `{"error": "請先入座（check-in）再進行校正"}`。

> 舊的 `POST /chair/calibrate/auto` 仍可用（後端立即計算、同步回傳），但比較不準，改版時請換成上面的新流程。

### 3. 離座 `POST /chair/checkout`（無 body）

### 4. 目前坐姿：`GET /posture/history?limit=1`

流程跟之前一樣：椅子送資料 → 後端 AI 模型分析坐姿 → App 讀最新一筆顯示。建議每 5 秒查一次。

```json
[{ "id": 114484, "timestamp": "2026-10-18T16:42:33+08:00",
   "posture": "left", "posture_display": "身體左傾", "confidence": 0.94,
   "seat_pressure_data": {...}, "back_pressure_data": {...}, "physio_advice": null }]
```
- 直接顯示 `posture_display`（中文）
- 坐姿代碼：`normal`、`left`、`right`、`forward`、`recline`、`sedentary`（久坐）、`empty`（沒人坐）
- `confidence` 為 AI 判斷的信心（0～1），有時是 null（由規則判斷，例如久坐）

### 5. 今日坐姿分布：`GET /posture/today`（11/22 新增）

**「今日坐姿分布」圓餅圖請改用這支，不要再用 `posture/history` 的筆數計算**。原本拿最近 100 筆來數：
一筆紀錄代表的時間長短不一（韌體坐著不動約 5 秒一筆、動來動去每秒 1～2 筆），筆數不是次數，比例也不是時間比例；
而且 100 筆只有最近幾分鐘，舊資料被擠掉時數字還會變小。

```json
{"date": "2026-11-22", "sitting_minutes": 214.0, "updated_at": "2026-11-22T15:30:00+08:00",
 "postures": [
   {"posture": "normal",  "display": "標準坐姿", "minutes": 150.0, "ratio": 0.701, "episodes": 9, "records": 812},
   {"posture": "recline", "display": "過度後仰", "minutes": 45.0,  "ratio": 0.21,  "episodes": 6, "records": 301}
 ]}
```

- 今天＝台灣時間 00:00 起，數字只會隨時間增加，不會變小
- 圓餅圖用 `ratio`（時間比例）；右側清單建議顯示「`minutes` 分鐘・`episodes` 次」
- `episodes`：這個坐姿出現幾次，同一坐姿連續 10 秒以上才算一次（模型偶爾會在相鄰坐姿間短暫跳動，那些不算次數，但時間照算）；離座回來或資料中斷超過 10 秒算新的一段
- `records` 是資料筆數，只供除錯，不要顯示成「次數」
- **不含「無人就坐」**（那不是坐姿，也不需要調整）；總坐著時間看 `sitting_minutes`
- `postures` 依分鐘多到少排序；今天還沒坐過時是空陣列
- 建議每 30～60 秒查一次即可

### 5. 椅子狀態

| API | 說明 |
|---|---|
| `GET /chair/status?device_id=` | 某張椅子的狀態（需登入）：`device_id`、`online`、`active`、`mine`、`username`、`since`、`calibrated`、`battery`（不帶參數＝目前唯一那張實體椅子）。別人坐時 `username`＝「（其他使用者）」、`since`＝null、`calibrated`＝false。自己坐且椅子在線時另回 `posture`／`posture_display`（最近 60 秒內的坐姿，沒有則 null），AI 建議請帶這個坐姿 |
| `GET /chairs` | 所有椅子清單（不需登入）：`device_id`、`online`、`active`、`mine`、`username`、`since`、`last_seen`、`firmware`、`battery`。只有自己坐的椅子回傳自己的帳號與入座時間；別人坐的 `username`＝「（其他使用者）」、`since`＝null |

`online`：以椅子自己回報的連線狀態為準（韌體 2.0），斷電或斷網約 20～25 秒後變成 `false`。椅子沒人坐時 30 秒才送一筆資料，`last_seen` 舊一點是正常的，請以 `online` 判斷。

`battery`（11/21 新增）：椅子最後一次回報的電量，`{"present": true, "percent": 65, "voltage": 7.567, "updated_at": "..."}`；從沒收到過時是 `null`。椅子約 5～30 秒回報一次，`updated_at` 舊一點是正常的。**`present` 為 `false` 時請顯示「未偵測到電池」，不要顯示「沒電」或 0%**（此時 `percent`、`voltage` 是 `null`）。

---

## 三、AI 建議（非同步）

教授要求 AI 建議不能讓使用者卡著等，所以改成「先拿任務編號、再查結果」。

**1. 送出** `POST /agent/jobs`
```json
{ "posture": "left", "user_message": "" }
```
- `posture` 必填：`normal`／`left`／`right`／`forward`／`recline`／`sedentary`（`empty` 不行）
- `user_message` 選填，最多 500 字；沒填送空字串、`null` 或不帶都可以
- 立即回應 202：`{"job_id": "...", "status": "queued", "poll_url": "/api/agent/jobs/<job_id>", "reused": false}`
- 5 分鐘內用同坐姿、同文字再送一次（例如沒等回覆就離開頁面又重按），回的是原本那筆任務（`reused`: true，`status` 可能已是 running／done），不會再呼叫 AI、也不多算次數；照樣用 `poll_url` 查結果即可
- 沒入座或椅子不在線回 409：`{"error": "請先入座，等椅子偵測到坐姿後再取得 AI 建議。"}`（12/07 起；不建立任務，直接把 `error` 顯示給使用者即可）

**2. 每 2 秒查一次** `GET /agent/jobs/<job_id>`

| status | App 要做什麼 |
|---|---|
| `queued`、`running` | 繼續等，顯示「AI 分析中…」 |
| `done` | 讀 `posture_display`、`advice`、`recommended_exercises`（伸展動作＋影片；AI 拒答時為空陣列，不要顯示影片區），停止查詢 |
| `failed` | 顯示 `error`（中文），停止查詢 |

- 通常 6～25 秒完成，網路慢時較久；後端最多等 150 秒就會變成 done 或 failed；**查詢 180 秒還沒結果就可以停止**
- 問到藥物、診斷、減重、懷孕等範圍外的問題，`advice` 會是「根據目前知識庫，我無法回答此問題，建議諮詢專業醫師或物理治療師。」，請照常顯示
- 只能查自己的任務，查別人的 404
- `steps` 是 AI 的決策過程，App 不需要顯示

### 伸展動作的統一格式（10/31 起）

`recommended_exercises`（AI 建議）和下面的 `tasks`（花園每日任務）每個動作格式相同：

```json
{ "id": 4, "group": "chest-open", "title": "胸部擴展伸展",
  "description": "說明文字", "posture": "forward",
  "duration_sec": 30, "duration": "30 秒",
  "video_url": "https://www.youtube.com/watch?v=FO0adb9RZCI" }
```

- **`id` 是數字**，兩支 API 共用同一份動作清單（知識庫 18 個動作），同一個 id 永遠是同一個動作
- `group` 是動作類別：名稱不同但實際動作相同的（例如 4 胸部擴展伸展、14 胸椎伸展）group 相同
- 舊欄位 `name`、`youtube_url`、`youtube_title`、`target_muscles`、`reps` 仍保留

---

## 三之二、健康花園每日任務

### `GET /agent/stretch-plan`

```json
{ "success": true, "source": "ai", "generated_at": "2026-10-31T18:54:23+08:00",
  "tasks": [ {動作，格式同上}, {…}, {…} ] }
```

- **每天固定 3 個任務**，同一天再查 `id` 不變，可以照常用 `id` 判斷今天做過沒（台灣時間每天換新）
- 依使用者近 7 天坐姿產生，每個人不同；`description` 是 AI 依他的坐姿寫的個人化說明，影片連結一律來自知識庫
- **不會跟 AI 建議重複**：以 `group` 判斷。使用者當天之後才問 AI 時，再呼叫這支 API **只會換掉重複的那幾個任務**，其他任務的 `id` 不變。所以 AI 建議完成後，請重新呼叫一次 stretch-plan
- `source`：`ai`（AI 產生）、`rule`（AI 暫時失敗，依坐姿頻率查表，一樣是 3 個任務）、`general`（坐姿資料不足，通用安全動作，例如眼睛放鬆、小腿伸展）。三種都照常顯示即可
- 只有後端出錯時才會回 `{"success": false, "message": "目前無法產生今日伸展計畫，請稍後再試", "tasks": []}`（HTTP 500），`tasks` 永遠是陣列
- 第一次產生約 2～5 秒（呼叫 AI），之後當天都是立即回應
- 舊欄位 `posture_stats`、`recommended_exercises` 等仍保留

### `POST /wellness/complete`：完成任務時回報

```json
{ "exercise_id": 4, "source": "daily", "feedback": "肩膀比較鬆了" }
```

- `exercise_id`：動作的 `id`（數字）；`source`：`daily`（花園每日任務）或 `ai`（AI 建議的動作）；`feedback` 選填，200 字以內
- 第一次回報 **201**；同一個動作同一天重複回報 **200** 並附 `"already_completed": true`（不重複記錄）
- 錯誤 400：`{"error": "..."}`
- 後端會參考完成紀錄，昨天做過的動作今天盡量不再出

### `GET /wellness/history?days=30`

回傳自己的完成紀錄（新到舊），換裝置也看得到：`{"days": 30, "count": 1, "completions": [{"exercise_id", "title", "source", "feedback", "date", "completed_at"}]}`。

### `GET /wellness/garden`：花園點數、等級、連續天數（11/21 新增）

```json
{"points": 105, "level": 2, "points_in_level": 5, "level_size": 100, "streak": 3,
 "total_completions": 7, "active_days": 7, "completed_today": 1}
```

- **點數、等級、連續天數改由後端計算，App 不要再自己算或存在本機**。原本存在 SharedPreferences（網頁版是瀏覽器 localStorage），換瀏覽器、`flutter run` 換埠號、換手機都會歸零
- 規則與現在的 `wellness_controller.dart` 相同：每完成一個動作 +10、當天第一個再 +5、每 100 點升一級；連續天數從今天往回數（今天還沒完成時為 0）
- 依**全部**完成紀錄計算，10/31 起回報過的任務都會算進去
- `POST /wellness/complete` 的回應也多了 `garden` 欄位（內容同上），完成任務後直接用它更新畫面，不用再查一次
- 每日任務 API 失敗時的備用任務（id 是文字，如 `neck-reset`）不會回報後端，也就不會加點

**`wellness_controller.dart` 要改的地方（zhen 分支）**
1. `api_service.dart` 新增 `getWellnessGarden()`：`GET wellness/garden`，回傳 Map（寫法同 `getWellnessHistory`）；`completeWellnessTask` 改成回傳回應裡的 `garden`（失敗回 null）
2. `initialize()`：不再從 SharedPreferences 讀 `points`、`streak`，改成呼叫 `getWellnessGarden()` 設定 `points`、`streak`
3. `completeTask()`：用回應的 `garden` 更新 `points`、`streak`，刪掉 `points += earnedPoints` 與 `_recalculateStreak()`
4. `level`、`pointsInLevel` 可以直接用後端的 `level`、`points_in_level`（現有的計算公式結果相同，不改也可以）
5. `_persist()` 不再寫入 `points`、`streak`

---

## 四、通知

`GET /notification/history?limit=50`
```json
{ "count": 2, "notifications": [
    { "id": 16651, "kind": "auto_checkout", "message": "已自動離座：椅子 10 分鐘沒有偵測到人，回來後請重新入座", "timestamp": "...", "is_sent": false },
    { "id": 16650, "kind": "posture", "message": "坐姿提醒：身體左傾", "timestamp": "2026-10-18T08:42:33Z", "is_sent": false } ] }
```

| `kind` | 意思 | App 要做什麼 |
|---|---|---|
| `posture` | 坐姿提醒、久坐提醒 | 照常顯示（椅子自己會震動，App 不用另外處理）。新韌體的椅子**實際震動時**才產生，同一段壞坐姿只通知一次；久坐（正式 30 分鐘）訊息為「久坐提醒：已連續坐 30 分鐘，起來活動一下吧」。椅子斷網期間的提醒會在連線後補上，`timestamp` 是實際發生時間 |
| `auto_checkout` | 自動離座：椅子連續 10 分鐘沒人（或椅子離線） | ① 跳出系統通知（見下）② 使用者回到 App 時詢問「要重新入座嗎？」，按下去呼叫 `POST /chair/checkin` |
| `weekly` | 每週坐姿報告 | 照常顯示 |

**跳出系統通知**（App 開著時，輪詢讀到新的 `auto_checkout` 通知就跳出）：
- 網頁版：瀏覽器內建通知（Notification API，第一次需要使用者允許）
- iOS：本機通知（例如 flutter_local_notifications）
- App 關著時的推播（Web Push／APNs）之後再做

通知沒有 `posture` 欄位，坐姿名稱寫在 `message` 裡。

**只查某一類通知**：加上 `kind`，後端先篩選這一類再取最新 `limit` 筆（只查自己的、由新到舊）。例如最近三份週報：
`GET /notification/history?kind=weekly&limit=3`
提醒再多也不會把週報擠掉，前端「從最多 200 筆裡找週報」的備援可以拿掉。

- `kind` 只接受 `posture`、`auto_checkout`、`weekly`；`limit` 為 1～200（預設 50）。不合法時回 400。
- 不帶 `kind` 時和以前一樣，回傳所有類型。

---

## 五、錯誤格式

| 情況 | 格式 | 可以直接顯示的欄位 |
|---|---|---|
| 欄位格式錯誤 | `{"schema_error": "..."}`（400） | — |
| 帳號／密碼相關 | `{"success": false, "error_code": "...", "message": "..."}` | `message` |
| 椅子、AI、校正相關 | `{"error": "..."}` | `error` |
| 沒登入或 Token 錯 | `{"detail": "..."}`（401） | — |

`error_code` 可能值：`USER_NOT_FOUND`、`INVALID_PASSWORD`、`ACCOUNT_EXISTS`、`EMAIL_MISMATCH`、`INVALID_CODE`、`EMAIL_SEND_FAILED`
