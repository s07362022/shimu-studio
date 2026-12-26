# 拾幕 Studio 1.2

Windows 桌面字幕工具，支援 Whisper 辨識、雙語字幕編輯、Demucs 人聲分離和卡拉 OK 影片輸出。

## 與舊版的差異

| 版本 | 主要用途 |
| --- | --- |
| [Whisper_VideoToTxt](https://github.com/s07362022/Whisper_VideoToTxt) | 用 Whisper 將影片語音轉成文字，提供英翻中與文字檔輸出。 |
| 拾幕 Studio 1.1 | 在桌面時間軸編輯雙語字幕，分離人聲與伴奏，匯出 SRT、ASS 或帶字幕的影片。 |
| **拾幕 Studio 1.2** | 加入本機 AI 翻譯工作室。模型先讀上下文，再依風格翻譯。可並排比較草稿、校稿與鎖定手動譯文。 |

例如處理一首英文歌時，可以先選「饒舌／嘻哈」和「情感意譯」，試譯五句。遇到雙關可查看解釋或比較三種譯法，確認後再套用。AI 可能誤判俚語或誤聽的歌詞，建議在輸出前對照音訊校稿。

## 啟動

在 Windows 安裝 Python 3.10，將含字幕濾鏡的 Windows 版 `ffmpeg.exe` 放在 `shimu.py` 同一層，再從專案根目錄執行下列 PowerShell 指令。

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -X utf8 -m pip install -r requirements.txt
python -X utf8 -B shimu.py
```

若要建立桌面啟動器，在相同環境執行 `.\tools\build.ps1`。啟動器仍需本機 Python 環境、專案原始碼和 FFmpeg。

## AI 翻譯

先在本機安裝並啟動 Ollama，準備聊天模型，例如執行 `ollama pull qwen2.5:latest`。AI 翻譯工作室只會向 `127.0.0.1:11434` 連線使用本機模型。若另選 Google 翻譯，字幕文字會送到線上服務。

1. 匯入影片，執行語音辨識或匯入 SRT。Whisper 預設使用本機模型，首次使用可在辨識視窗允許下載。
2. 按 **Ctrl+Shift+T**，選擇模型、內容類型和翻譯風格，視需要補充專有名詞。
3. 先試譯五句，再翻譯全片。校對人名、俚語和辨識不清的段落後，套用草稿。

完整操作、離線翻譯與卡拉 OK 流程請參閱[拾幕使用指南](拾幕使用指南.txt)。安裝檔、模型、影片與使用者專案不隨儲存庫提供。

## 測試

```powershell
python -X utf8 -B -m unittest discover -s tests
python -X utf8 -B shimu.py --self-test
```
