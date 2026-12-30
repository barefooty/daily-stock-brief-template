# 每日股票晨報（免費雲端自動寄信版）

每週一到週五早上 08:30（台灣時間），自動由 GitHub 雲端幫你抓完隔夜美股、台指期夜盤、持股損益、技術訊號、法人籌碼與台股新聞，整理成一封好讀的 HTML 晨報寄到你的 Gmail 信箱。

**不用開電腦、不用裝 Python、完全免費。**

---

## 只要 4 步就能開跑（全程在瀏覽器操作，約 15 分鐘）

### 第 1 步：複製一份「私人」副本
1. 登入或註冊免費的 [GitHub 帳號](https://github.com/)。
2. 在這個頁面右上角按綠色的 **Use this template** → **Create a new repository**。
3. 倉庫名稱隨便取（例如 `my-stock-brief`）。
4. ⚠️ **權限一定要選 Private（私人）**！因為等等會填你自己的持股與成本，設私人只有你看得到。
5. 按 **Create repository** 完成複製。

---

### 第 2 步：把股票清單換成你自己的
1. 在剛建好的倉庫頁面，點開 **`config.json`**，按右上角鉛筆圖示（Edit）直接在網頁修改。
2. 找到 `"holdings"`（你的持股）與 `"watching_not_owned"`（關注清單），照下面範例改：

```json
"holdings": [
  {"code": "0050.TW", "name": "元大台灣50", "category": "ETF", "shares": 200, "avg_cost": 185.5, "buy_reason": "長期存股"},
  {"code": "2330.TW", "name": "台積電", "category": "晶圓代工", "shares": 30, "avg_cost": 1020.0, "stop_loss": 950, "buy_reason": ""}
]
```

**欄位小提醒**：
- `code`：台灣上市股加 **`.TW`**（例如 `2330.TW`），上櫃股加 **`.TWO`**（例如 `8299.TWO`）。
- `shares`：持有股數（1 張 = `1000` 股，零股就寫實際股數）。
- `avg_cost`：平均買進成本（用來算帳面損益）。
- `stop_loss`：選填，填價格就會在跌破時自動標紅提醒；不想設寫 `null` 或刪掉這個欄位即可。
- 目前還沒買股票：直接寫成 `"holdings": []` 就好。
- 改完按右上角 **Commit changes** 存檔（注意每列結尾的逗號，最後一列不要加逗號）。

---

### 第 3 步：申請 Gmail 應用程式密碼並鎖進 GitHub Secrets
> 什麼是「應用程式密碼」？它是 Google 專門給小工具用的 16 碼專用鑰匙，跟你原本的 Google 密碼分開，隨時可以撤銷，也不會寫在任何檔案裡。

1. 到你的 [Google 帳號安全性設定](https://myaccount.google.com/security)，確認已開啟 **兩步驟驗證**。
2. 前往 [應用程式密碼頁面](https://myaccount.google.com/apppasswords)，名稱輸入 `股票晨報`，按「建立」，把畫面出現的 **16 碼英文密碼** 複製下來。
3. 回到你的 GitHub 私人倉庫頁面，點上方 **Settings** → 左邊 **Secrets and variables** → **Actions**。
4. 按 **New repository secret**，新增這兩個（名稱大小寫要完全一樣）：
   - 名稱 `GMAIL_ADDRESS` → 填入你的 Gmail（例如 `yourname@gmail.com`）
   - 名稱 `GMAIL_APP_PASSWORD` → 貼上剛剛拿到的 16 碼應用程式密碼

---

### 第 4 步：手動試寄第一封信
1. 點倉庫上方的 **Actions** 分頁。
2. 點左邊的 **每日股票晨報** → 按右邊 **Run workflow** → 再按一次綠色的 **Run workflow**。
3. 等約 1 分鐘出現綠色勾勾 ✅，打開 Gmail 收件匣看到晨報就大功告成了！

---

## 使用小提醒

- **寄信時間會稍微浮動**：排程設在台灣平日 08:30，免費雲端尖峰時可能延後 5 到 20 分鐘才寄到，屬正常現象。
- **60 天沒改名單會自動暫停**：GitHub 規定倉庫超過 60 天沒有任何改動，會自動停用定時排程並寄信通知你。收到信時點回 Actions 按一下「Enable workflow」就能恢復。
- **本工具僅整理公開行情與技術指標，不構成買賣建議，投資決策請自行判斷。**

---

Made by Chrissy Liu
