<p align="center"><img src="docs/images/mark.png" alt="" width="64" height="64"></p>
<h1 align="center">MIDI Studio</h1>
<p align="center"><strong>在 Windows 上把錄音轉成鋼琴 MIDI，邊聽原音，邊修正每一顆音。</strong></p>
<p align="center">v0.2.37　·　Windows 10 / 11 x64　·　本機處理　·　繁體中文</p>

<p align="center">
  <strong><a href="https://github.com/ErttyOuO/MIDI-Studio/releases/latest/download/MIDI-Studio-Setup-x64.exe">下載最新版 Windows 安裝程式（x64）</a></strong>　·　<a href="https://github.com/ErttyOuO/MIDI-Studio/releases">版本紀錄與 SHA-256</a></p>

<p align="center"><a href="#快速開始">快速開始</a>　·　
  <a href="#選擇分析方式">分析方式</a>　·　
  <a href="#本機校對">本機校對</a>　·　
  <a href="#匯出與備份">匯出與備份</a>　·　
  <a href="docs/PACKAGING.md">安裝與更新</a>　·　<a href="#著作權與免責聲明">著作權與免責聲明</a>
</p>

![MIDI Studio 轉譜工作區，左側為匯入與歌曲清單，右側為同一時間軸上的波形、原音與 MIDI 混音滑桿和鋼琴卷軸](docs/images/workspace.png)

*示範曲〈晨光練習曲〉由程式合成。把滑桿向左拉聽原音，向右拉聽轉譜，在同一個小節比較旋律和伴奏。*

## 著作權與免責聲明

**請只處理你有權使用的音樂與錄音。** MIDI Studio 提供轉譜、編修與匯出工具。使用本軟體不會取得第三方歌曲、歌詞、演奏或錄音的授權。轉成 MIDI、樂譜或其他格式，也不會讓原有權利消失。

- **使用者責任**　匯入、重製、改編、分享、上傳、公開演出、販售或營利前，使用者應自行確認已取得所需授權，或符合適用法律的例外規定。個人使用、免費分享或標示出處都不當然代表取得授權。
- **禁止侵權與違法使用**　請勿利用本軟體擅自販售他人的歌曲轉譜、發布侵權內容、冒用他人作品或從事其他違法活動。商業使用還須遵守各模型、音色及相依元件的授權條款。
- **責任範圍**　本軟體按現況提供，作者與貢獻者不保證轉譜正確、輸出不侵權或適合特定商業用途。使用者應就自己的使用與散布行為承擔相應法律責任。在適用法律允許的最大範圍內，作者與貢獻者不對使用者侵權、未經授權營利或其他不當使用所引起的爭議、索賠、損害或損失負責。依法不得排除或限制的責任仍依法律規定辦理。

台灣使用者可參考[經濟部智慧財產局對樂譜重製與改作的說明](https://www.tipo.gov.tw/tw/copyright/692-16182.html)及[民法第 222 條](https://mojlaw.moj.gov.tw/LawContentExtent.aspx?LSID=FL001351&LawNo=222)。

## 快速開始

| 你手上的檔案 | 開啟方式 |
| --- | --- |
| Windows 安裝程式 | 下載並執行 [MIDI-Studio-Setup-x64.exe](https://github.com/ErttyOuO/MIDI-Studio/releases/latest/download/MIDI-Studio-Setup-x64.exe)，安裝後從桌面或開始功能表開啟。 |
| GitHub 原始碼 | 選 **Code → Download ZIP** 並完整解壓縮，或直接 clone 專案。在專案根目錄雙擊 `Start-MIDI-Studio.cmd`。 |

首次安裝需要網路及數 GB 可用空間。安裝工具會檢查 Python 3.12、Git 和 FFmpeg，必要時透過 WinGet 安裝，再準備套件、模型和音色。部分模型會在第一次分析時下載。支援 CPU 與相容的 NVIDIA GPU。若缺少 WinGet 或想指定 CPU，請參考[手動安裝說明](docs/PACKAGING.md)。

1. **匯入**　拖入 WAV、MP3、FLAC、M4A、Opus 等音檔。一般匯入每檔上限 300 MB、30 分鐘。長錄音可用「長音樂分段」。
2. **選擇模式**　第一次建議用一段鋼琴獨奏，選「純鋼琴」。可以先分析 30 秒，確認效果後再完整轉錄。
3. **聽同一段**　拖曳播放位置，切換原音與 MIDI。鋼琴卷軸可用 Shift 加滾輪水平瀏覽，不會移動播放位置。
4. **校對並下載**　完整轉錄後，框選要調整的段落。確認結果後按「下載全鋼琴 MIDI」或「下載音符 TXT」。

## 選擇分析方式

| 音源與目的 | 模式 | 保留或調整的重點 |
| --- | --- | --- |
| 獨奏、翻彈或練習錄音 | **純鋼琴** | ByteDance Piano 辨識原演奏的起音、力度與踏板，必要時使用 Basic Pitch 備援。可局部重算快速句、延音、落鍵和半音。 |
| 將人聲與完整編曲改編為雙手鋼琴 | **動畫歌鋼琴改編** | Tsumugi V2 生成主旋律與伴奏，適合從完整歌曲開始編曲。 |
| 低音律動、反拍和主唱收音很重要 | **Groove** | 對照分離後的人聲和伴奏，調整左手節奏與右手音尾。 |

後兩種模式需要額外安裝 Tsumugi。在專案目錄執行下列指令。使用安裝版時，請先開啟 `%LOCALAPPDATA%\Programs\MIDI Studio`。

```powershell
powershell -ExecutionPolicy Bypass -File .\setup-tsumugi.ps1
```

## 本機校對

聽見旋律上方多出一個高音時，可以先確認它是獨立落鍵、真正的八度，還是泛音。完整的純鋼琴轉譜可在電腦上比對原音與同曲相似樂句，無須 API 金鑰。

1. 按 **本機校對**，框選波形或輸入起訖時間，再按「本機校對多餘音」。
2. 逐一比較 **原音 → 目前鋼琴 → 試移除此音**。試聽會一併暫時移除已勾選的音，尚未寫入歌曲庫。
3. 只勾選確認多出的音，按「移除勾選的音並儲存」。需要時可用「復原上一版」。

![三個候選音分別列出音高、起音、時值、相似樂句位置及三種試聽按鈕，示例僅勾選第一個音](docs/images/review.png)

> 圖中只勾選了 0:08.250 的 C6。候選音是供聽辨的線索，弱奏和真八度也有可能被列出。每次最多 12 段、合計 90 秒，最多列出 24 顆中高音。沒有原音分析快取時需重新轉譜。此功能不會依文字指令補音、移調或重寫旋律。

## 匯出與備份

| 格式 | 適合用途 |
| --- | --- |
| MIDI | 在編曲或製譜軟體中繼續編輯。也可重新匯入自己的 MIDI，綁定錄音比對。 |
| 音符 TXT | 查看時間、音高、力度、拍號和踏板，方便逐段核對。 |
| WAV | 在支援的改編模式中用 PianoGlow 混合鋼琴、鼓組、原曲貝斯與其他伴奏，也可單獨輸出聲部音訊。 |

鼓組、貝斯與其他伴奏是音訊分軌。目前沒有獨立鼓組或吉他 MIDI 匯出。

歌曲庫預設保存在 `%LOCALAPPDATA%\MIDI-Studio\song-library`。備份前請等工作完成，結束服務後複製整個資料夾，重要成果也建議另存 MIDI。可在「儲存管理」查看用量及清理可重建暫存。

## 常見問題

<details>
<summary>關閉視窗後要怎麼重開或釋放記憶體？</summary>

安裝版的服務會留在 Windows 系統匣。雙擊圖示可重開工作區，右鍵選「結束本機服務」可釋放資源。原始碼版請保留啟動視窗，若瀏覽器未自動開啟，請使用終端顯示的本機網址，預設為 `http://127.0.0.1:18765/`。

</details>

<details>
<summary>為什麼看不到本機校對或下載按鈕？</summary>

先確認已完成整首轉錄並有音符。30 秒試聽片段僅供比較。「本機校對」適用於完整純鋼琴成果，改編模式與外部匯入的 MIDI 不提供這項移除功能。若看到版本不一致的提示，請先複製草稿並等任務完成，再結束舊服務並重開。

</details>

## 整理 AI 調整提示詞

「AI 調整提示詞」可整理需要人工或其他工具判斷的問題。複製只會複製文字，音檔與 MIDI 由你決定是否另行提供。

![為 0:08.100 到 0:13.800 勾選主旋律漏音，另有音高、節奏、殘響及自訂問題選項](docs/images/ranges.png)


在有音符的轉譜結果中，按一下波形可以跳到該時間，拖曳才會框出段落。以下兩種順序都能把起訖時間帶入同一份提示詞。

- **先按 AI**　按匯出區的「AI 調整提示詞」，在波形或鋼琴卷軸拖曳。放開就會產生文字，底部會顯示段數。可以繼續框選，或按「查看提示詞」移到預覽。
- **先框選**　先拖曳一段，再按浮動工具列的「用這段產生 AI 提示詞」或上方的「AI 調整提示詞」。若已在進階編修點選單顆音符，按上方按鈕也能帶入它的起訖時間。

進入 AI 後，繼續拖曳會新增段落。想精確指定時間，可在「輸入時間」填入 `0:14.096` 和 `0:25.208`，再按「加入時間範圍」。清單依時間排列，完全相同的區間只收一次。單一段落可以循環試聽，多段暫停循環。

每段可勾選「音高或調性不對」等問題，也可寫「自訂問題」。最下方的補充適用於整首。檢閱後按「複製提示詞」，再貼到你使用的 AI。試聽片段附上換算後的來源時間，裁切或分段後的工作區仍從 0:00 起算。

**先複製，再退出或換歌。** 退出 AI 會清空這次的提示詞草稿，保留原本的一般編修選區。換歌會清空前一首的選取和草稿。詳細操作與回測見 [v0.2.35 專案檢查紀錄](docs/audit-v0.2.35.md)。

在 Firefox 或 Chrome 可於每段「自訂問題」按「語音輸入」，允許麥克風後說話，再按「停止並轉文字」。每次可錄 30 秒，辨識出的繁體中文會加在該段現有文字後面，可直接修改。首次辨識會下載約 148 MB 的 Whisper base 模型，之後可離線使用。語音由本機 CPU 處理，錄音不會存到歌曲庫或送到外部辨識服務。

## 開發與打包

日常使用請雙擊 `Start-MIDI-Studio.cmd`。要製作分享用 ZIP，請雙擊 `Package-MIDI-Studio.cmd`，成品會放在 `dist/`。

| 位置 | 內容 |
| --- | --- |
| `app.py`、`src/` | 本機伺服器、轉譜與音訊處理模組 |
| `web/`、`assets/` | 網頁介面、素材與授權說明 |
| `windows/` | Windows 啟動器、Inno Setup 安裝腳本及圖示 |
| `tests/`、`experiments/` | 自動化測試、實驗紀錄與重現方法 |
| `docs/` | 安裝、打包、更新說明與開發歷程 |
| `outputs/` | 本機實驗與轉譜輸出，請保留需要的成果 |
| `engine/`、`.venv/`、`.downloads/` | 引擎、Python 環境與下載資源，移動可能影響啟動 |

從根目錄單獨匯入處理模組時，請先將 `src` 加入 Python 搜尋路徑。啟動程式與下方的測試指令已自動處理。

完整原始碼環境可用 `.\.venv\Scripts\python.exe -m unittest discover -s tests` 執行測試。Windows 安裝包的建置方式見[打包指南](docs/PACKAGING.md)。

- [實驗與重現方法](experiments/README.md) · [開發歷程](docs/DEVELOPMENT_HISTORY.md)
- [v0.2.36 回歸紀錄](docs/audit-v0.2.36.md) · [v0.2.35 操作驗收](docs/audit-v0.2.35.md)

## 模型與音色來源

依賴與素材依各自授權使用。分享目錄包含原始碼、文件及測試，模型權重和音色檔由安裝流程另外取得。Tsumugi 的鋼琴改編與 SheetSage2-Refined 模型權重採 CC BY-NC 4.0，請依上游各模型的使用條件。試聽可用 GeneralUser GS 或 Yamaha Disklavier，授權與來源見 [GeneralUser GS 授權](assets/GeneralUser-GS-LICENSE.txt) 與 [Yamaha Disklavier 授權](assets/Yamaha-Disklavier-LICENSE.txt)。

- [YourMT3](https://github.com/mimbres/YourMT3) · [Basic Pitch](https://github.com/spotify/basic-pitch) · [ByteDance Piano Transcription](https://github.com/bytedance/piano_transcription)
- [Tsumugi Piano Cover](https://github.com/anime-song/tsumugi-piano-cover) · [SheetSage2-Refined](https://huggingface.co/anime-song/SheetSage2-Refined)
- [GeneralUser GS](https://github.com/mrbumpy409/GeneralUser-GS) · [FreePats Yamaha Disklavier](https://freepats.zenvoid.org/Piano/acoustic-grand-piano.html)
- [語音輸入使用的 faster-whisper base 模型](https://huggingface.co/Systran/faster-whisper-base)
