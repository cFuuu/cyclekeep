# cyclekeep 專案規則

## 權限例外（覆蓋全域「不 push」）
- 每完成一個 GitHub issue 並實際執行驗證後，可直接 push 到 `origin/main`，不必再詢問；該 issue 的 commit 訊息加 `Closes #N`
- 未完成 issue 的中間 commit 不 push
- 本 repo 為 public：push 前確認沒有 `.env` 或機敏資料
