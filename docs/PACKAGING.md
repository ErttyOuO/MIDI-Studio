# MIDI Studio 打包、安裝與更新

## Windows 安裝版 v0.2.37

從 [GitHub Releases](https://github.com/ErttyOuO/MIDI-Studio/releases/latest) 下載並執行 `MIDI-Studio-Setup-x64.exe`。安裝到目前使用者的 `%LOCALAPPDATA%\Programs\MIDI Studio`，並建立桌面及開始功能表捷徑。這是連網安裝包，第一次會執行 setup.ps1，請預留數 GB 和下載時間。後續版本沿用相同依賴時直接啟動。動畫歌與 Groove 另依下節安裝。更新前請先從系統匣結束服務。解除安裝會移除專用環境與引擎，保留歌曲庫、共用音色和系統工具。

工作區透過本機服務開啟，優先使用 Edge 或 Chrome 的獨立視窗，找不到時改用預設瀏覽器。關閉工作區後服務仍在系統匣，雙擊可重開。需釋放記憶體時，右鍵選「結束本機服務」。

純鋼琴完整成果可按「本機校對」，加入時間後按「本機校對多餘音」。最多 12 段，共 90 秒。使用原音快取和同曲相似樂句列出最多 24 顆可疑中高音。可試聽原音、目前鋼琴，以及暫時移除此音與已勾選音符的效果。試聽使用標準鋼琴和短前奏，與完整音色和踏板尾音可能略有差異。勾選後確認儲存，支援復原上一版。文字說明仍供複製，不會傳送或自動改譜。

開發者在 Windows x64 使用 .NET Framework 4.x 的 csc 與 Inno Setup 7。執行 `windows\build.ps1 -Compiler '完整路徑\ISCC.exe'` 重建安裝檔。安裝程式不含個人歌曲、模型或測試資料。

## 更新 GitHub 發布版本

固定沿用 `MIDI-Studio` 工作目錄和 `main` 分支。用 Git 標籤區分版本，例如 `v0.2.37`。在 Releases 上傳安裝程式時，將成品命名為 `MIDI-Studio-Setup-x64.exe`，發布為最新版後即可沿用 README 的下載連結。請核對上傳後的 SHA-256。不要將安裝程式、模型或歌曲庫提交到 Git。

### 從開發目錄匯出原始碼

在開發目錄執行：

```powershell
.\Package-MIDI-Studio.cmd -GitHubDirectory '.\output\release-source'
```

請指定新的或空白的資料夾。此版本包含程式、啟動與打包工具、文件、測試、實驗說明與 `.gitignore`。它排除虛擬環境、模型、個人歌曲和轉譜產物。可在新資料夾初始化 Git，再透過 GitHub Desktop 或 Git 提交及發布。日後更新既有 GitHub clone 時，可先匯出到一個新的資料夾，檢視差異後將要提交的變更複製到 clone。

## 分享給新使用者

1. 在開發端雙擊 `Package-MIDI-Studio.cmd`。分享 `dist` 裡新產生的 `MIDI-Studio-日期時間.zip`。
2. 使用者在 Windows 10 或 11（x64）上將 ZIP **全部解壓縮**到可寫入的資料夾，再開啟解壓後的 `MIDI-Studio` 資料夾。
3. 雙擊 `Start-MIDI-Studio.cmd`。若缺 Python 3.12、Git 或 FFmpeg，啟動器會透過 Windows 的 WinGet 安裝，並在同一次啟動中下載 Python 套件、模型與試聽音色。依終端機或 Windows 提示完成安裝，保留啟動視窗即可在瀏覽器使用。
4. 先用短音檔試一次預設的純鋼琴辨識。第一次辨識時，依所選引擎可能另行下載模型。

ZIP 很小。首次安裝仍需網路、較長的下載時間和數 GB 磁碟空間。具備 NVIDIA GPU 的電腦會預設安裝 CUDA 12.8 版 PyTorch，其餘安裝 CPU 版。如果要指定 CPU，在專案資料夾執行 `powershell -ExecutionPolicy Bypass -File .\setup.ps1 -Cpu`，完成後照常用啟動檔。

純鋼琴預覽的 Yamaha 音色由啟動器另行下載，壓縮包約 35 MiB，安裝後約 113 MiB，存於 `%LOCALAPPDATA%\MIDI-Studio\soundfonts`，跨專案更新可共用。若暫時下載失敗，工作室會使用舊音色，下次啟動時重試。已完成的 Yamaha 試聽可在儲存管理清理，MIDI 仍可用來重新渲染。

若電腦沒有 WinGet，先安裝 [Windows 應用程式安裝程式](https://learn.microsoft.com/windows/package-manager/winget/)。亦可自行安裝 [Python 3.12](https://www.python.org/downloads/release/python-31210/)（含 `py` 啟動器）、[Git for Windows](https://gitforwindows.org/) 與 [FFmpeg](https://ffmpeg.org/download.html)（`ffmpeg` 和 `ffprobe` 都需加入 PATH）。完成後重新開啟 `Start-MIDI-Studio.cmd`。

## 動畫歌鋼琴改編與 Groove 測試版

先完成基本安裝，再在 `MIDI-Studio` 資料夾開啟 PowerShell，執行：

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-tsumugi.ps1
```

完成後即可選擇「動畫歌鋼琴改編」或「Groove（測試版）」。兩個模式共用 Tsumugi 來源辨識環境，預設位於 `%LOCALAPPDATA%\MIDI-Studio\tsumugi-v2`。模型權重會在首次實際使用時下載，分開計算下載時間與磁碟需求。鋼琴改編與 SheetSage2-Refined 權重的使用條件見上游，兩者為 CC BY-NC 4.0。 [Tsumugi Piano Cover](https://github.com/anime-song/tsumugi-piano-cover) · [SheetSage2-Refined 模型](https://huggingface.co/anime-song/SheetSage2-Refined)

## 更新現有安裝

瀏覽器分頁和本機服務分開運作。只關分頁，舊服務仍可能占用歌曲庫。啟動器偵測到同一份歌曲庫後會沿用原服務。若出現頁面與服務版本不同的提醒，先複製要保留的提示詞並等所有工作完成，再依下列步驟重開。已更新檔案時可略過步驟 2。請核對頁首的版本號，舊歌曲保留原本的產出版本。

1. 等轉譜與編修完成，再關閉 MIDI Studio 的瀏覽器頁面與啟動視窗。已完成結果保存在本機歌曲庫，手邊需要交付的版本也可另外下載成 MIDI／TXT。
2. 將新版 ZIP 解壓縮到原本 `MIDI-Studio` 資料夾的**上一層**，確認合併同名資料夾並覆蓋程式檔。
3. 重新雙擊 `Start-MIDI-Studio.cmd`。相同的套件與模型會繼續使用。如果基本安裝腳本或套件需求有變，啟動時會同步依賴。
4. 如果新版有改到 Tsumugi 的安裝腳本，而且你有使用動畫歌鋼琴改編，再執行一次 `setup-tsumugi.ps1`。它會在同一個獨立環境更新上游程式及依賴。

覆蓋更新會延用原有 `.venv`、`engine`、`.downloads`、音色庫與 Tsumugi 環境。若首次安裝因網路中斷，重新執行啟動檔即可重試。

## 開發端打包範圍

- 打包程式從專案根目錄與 `assets`、`docs`、`src`、`web`、`experiments`、`static`、`templates` 掃描程式、前端素材、依賴清單與文件。增加同類檔案後可直接重打包。
- ZIP 排除虛擬環境、引擎副本、模型權重、音色庫、音訊、MIDI 輸出、測試與快取。新增其他必要的原始碼目錄或素材類型時，更新 `package.ps1` 的清單並檢查 ZIP。
- 亦可執行 `Package-MIDI-Studio.cmd -OutputDirectory C:\somewhere` 指定輸出資料夾。打包完成會列印檔案大小、內容檔數和 SHA-256。
