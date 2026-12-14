# 轉譜實驗與回歸

用相同的音源、分析方式和起訖時間比較原音、現有輸出與候選修正。記下聽到的差異，再用 MIDI 或音符 TXT 確認落鍵次數、音高、時值及力度。手動聽感驗證與單元測試各有用途，測試通過只代表所涵蓋的案例。

| 遇到的情況 | 實驗與回歸入口 |
| --- | --- |
| 漸弱尾音被彈了好幾次 | [純鋼琴同鍵延音](../src/piano_decay.py)比對新起音，分辨衰減、真重彈與輕聲重彈。 `tests/test_piano_solo.py` |
| 快速下降或很輕的第三音漏掉 | [快速樂句](../src/piano_fast.py)及[落鍵校對](../src/piano_attacks.py)只在原音有足夠證據時補音或校正，保留演奏原有的快慢。 `tests/test_piano_solo.py` |
| 錄音殘響、高八度泛音或短雜訊變成新音 | [殘響清理](../src/piano_room.py)和[輕彈與八度校對](../src/piano_attacks.py)對照分頻能量、立體聲或相位。驗證時也要有真八度與弱奏對照。 `tests/test_piano_solo.py` |
| 伴奏有洞、高音搶唱或主唱尾音中斷 | [Groove 補伴奏](../src/groove_gaps.py)、[音域處理](../src/groove_register.py)與[主旋律延音](../src/groove_articulation.py)。驗證低音律動、真正休止與原有右手落鍵。 `tests/test_groove_gaps.py` · `tests/test_groove_register.py` · `tests/test_tsumugi_workflow.py` |
| 局部重跑改動了選區外或另一手 | [局部重算](../src/basic_pitch_workflow.py)驗證範圍拼接、保留軌與版本還原。 `tests/test_region_repair.py` |

表中的測試檔隨原始碼提供，安裝用 ZIP 省略測試。請在原始碼根目錄執行以下指令。單元測試使用程式合成的短音符資料。

```powershell
.\.venv\Scripts\python.exe -m unittest tests.test_piano_solo tests.test_groove_gaps tests.test_groove_register tests.test_region_repair tests.test_tsumugi_workflow
```

早期的 [YourMT3 轉錄](../src/transcription.py)、[極簡雙軌回測](../src/two_track.py)和 [品質評估](../src/quality.py)也保存在原始碼與回歸測試中，作為辨識方案的實驗紀錄。歌曲錄音、逐曲轉譜及對照輸出保留在原工作目錄。要與他人交換可重現樣例，可使用自行錄製或有權分享的短素材。
