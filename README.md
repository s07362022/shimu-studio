# 拾幕 Studio 1.1

Windows 桌面字幕工具，支援 Whisper 辨識、雙語字幕編輯、Demucs 人聲分離和卡拉 OK 影片輸出。

相較於舊專案 [Whisper_VideoToTxt](https://github.com/s07362022/Whisper_VideoToTxt) 的影音轉文字流程，拾幕加入可編輯時間軸、雙語字幕預覽、音軌分離和影片輸出。

本分支保留 1.1 基準。**[查看 1.2 的本機 AI 翻譯工作室與版本比較](https://github.com/s07362022/shimu-studio/blob/codex/shimu-1.2-local-translation/README.md)**，或閱讀 [1.1 使用指南](拾幕使用指南.txt)。

## 啟動

在 Windows 安裝 Python 3.10，將含字幕濾鏡的 Windows 版 `ffmpeg.exe` 放在 `shimu.py` 同一層，再從專案根目錄執行下列 PowerShell 指令。

```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -X utf8 -m pip install -r requirements.txt
python -X utf8 -B shimu.py
```

若要建立桌面啟動器，在相同環境執行 `.\tools\build.ps1`。啟動器仍需本機 Python 環境、專案原始碼和 FFmpeg。

## 測試

```powershell
python -X utf8 -B -m unittest discover -s tests
python -X utf8 -B shimu.py --self-test
```
