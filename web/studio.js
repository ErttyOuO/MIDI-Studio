const elements = Object.fromEntries([...document.querySelectorAll('[id]')].map(el => [el.id, el]));
const {openAnalysisGuide, analysisGuide, analysisStorageNotice, guideMode, guideTotal, guideJumpSize, guideSizeTitle, guideRuntime} = elements;
const {openCache, cacheDialog, cacheSummary, cacheList, cacheTarget, cleanCache, cacheMessage, progressDetail} = elements;
let guideSizes = null;
let storageRequest = null;
let runtimeStorageRequest = null;
function formatModelSize(bytes) {
  const unit = bytes >= 1e9 ? 1e9 : 1e6;
  return (bytes / unit).toLocaleString('zh-TW', {maximumFractionDigits:2}) + (unit === 1e9 ? ' GB' : ' MB');
}
function showGuideMode() {
  for (const row of analysisGuide.querySelectorAll('[data-guide-for]')) {
    row.hidden = !row.dataset.guideFor.split(' ').includes(guideMode.value);
  }
  if (!guideSizes) {
    guideTotal.textContent = '—';
    return;
  }
  const sizes = [...guideTotal.parentElement.querySelectorAll('[data-model-size]:not([hidden])')]
    .map(row => guideSizes[row.dataset.modelSize]);
  const installed = sizes.filter(Number.isFinite);
  guideTotal.textContent = installed.length ? formatModelSize(installed.reduce((a, b) => a + b, 0)) +
    (installed.length < sizes.length ? '（部分檔案）' : '') : '未找到本機檔案';
}
guideMode.addEventListener('change', showGuideMode);
guideRuntime.addEventListener('toggle', async () => {
  if (!guideRuntime.open || runtimeStorageRequest) return;
  const fields = guideRuntime.querySelectorAll('[data-model-size]');
  try {
    runtimeStorageRequest = fetchJson('/analysis-storage?scope=runtime');
    const sizes = await runtimeStorageRequest;
    for (const field of fields) {
      const bytes = sizes[field.dataset.modelSize];
      field.textContent = Number.isFinite(bytes) ? formatModelSize(bytes) : '未找到本機檔案';
    }
  } catch {
    for (const field of fields) field.textContent = '無法讀取';
  } finally {
    runtimeStorageRequest = null;
  }
});
guideJumpSize.addEventListener('click', () => {
  guideSizeTitle.focus({preventScroll:true});
  guideSizeTitle.scrollIntoView({block:'start'});
});
openAnalysisGuide.addEventListener('click', async () => {
  guideMode.value = (longActive ? clipWorkflow : workflow).value;
  if (!guideMode.value) guideMode.value = 'piano_solo';
  showGuideMode();
  analysisGuide.showModal();
  analysisGuide.scrollTop = 0;
  analysisStorageNotice.hidden = false;
  analysisStorageNotice.textContent = '正在讀取本機檔案用量…';
  const fields = [...analysisGuide.querySelectorAll('[data-model-size]')].filter(field => !guideRuntime.contains(field));
  try {
    storageRequest ??= fetchJson('/analysis-storage?scope=models').finally(() => { storageRequest = null; });
    guideSizes = await storageRequest;
    for (const field of fields) {
      const bytes = guideSizes[field.dataset.modelSize];
      field.textContent = Number.isFinite(bytes) ? formatModelSize(bytes) : '未找到本機檔案';
    }
    showGuideMode();
    analysisStorageNotice.hidden = true;
  } catch {
    guideSizes = null;
    showGuideMode();
    for (const field of fields) field.textContent = '—';
    analysisStorageNotice.textContent = '目前無法讀取容量。請用新版服務開啟工作室後再試。';
  }
});
const {audio, midiAudio, file, drop, status, stage, percent, progress, error, fileNotice, separationNotice, rhythmNotice, pianoDecayNotice, workflow, play, seek, end, wave, roll, zoom,
       fileName, balance, volume, volumeDb, mute, previewMode, arrangeCover, empty, trackEmpty, trackList, exports, pianoLink, tracksLink, leadLink, noteTextLink,
       styleComparison, analysisStyle, compareStyle, auditionStyle, styleHelp, previewNotice, liveNotice,
       pianoToneControl, pianoTone, pianoToneNotice,
       uploadScopeLabel, uploadScope, uploadStartLabel, uploadStart, previewClip, trimImportLabel, trimImport,
       sourceHeading, clipCreditLabel, clipStyleLabel, queueClip,
       midiBinding, bindAudio, bindingFile, boundAudio,
       queuePanel, queueSummary, songList, songRowTemplate, queueNotice, uploadNotice, sectionEdit, selectRange, rangeStart, rangeEnd,
       editScope, selectionInfo, loopRange, beforeEdit, beforeLabel, compareHint, editNotice, shiftMs, shiftPitch, stretch, addPitch,
       repairBar, repairRange, clearRange, undoOutside, advancedEdit} = elements;
const theme = getComputedStyle(document.documentElement);
const themeColor = name => theme.getPropertyValue('--' + name).trim();
const colors = Array.from({length:8}, (_, index) => themeColor('track-' + (index + 1)));
const canvasColors = {
  grid: themeColor('roll-grid'), octave: themeColor('roll-octave'), ruler: themeColor('roll-ruler'),
  row: themeColor('roll-row'), blackRow: themeColor('roll-row-black'),
  key: themeColor('roll-key'), blackKey: themeColor('roll-key-black'), keyLabel: themeColor('roll-key-label'),
  time: themeColor('roll-time'), waveUnplayed: themeColor('wave-unplayed'), wavePlayed: themeColor('wave-played'),
  cursor: themeColor('cursor'), selection: themeColor('selection'), selectionEdge: themeColor('selection-edge'),
};
const rulerFont = '11px ' + themeColor('font-mono');
const names = {'Piano':'鋼琴','Acoustic Piano':'鋼琴','Electric Piano':'電鋼琴','Guitar (clean)':'清音吉他','Guitar (distortion)':'破音吉他','Singing Voice':'人聲','Singing Voice (chorus)':'合唱','Drums':'鼓組',
  'Bass':'貝斯','Guitar':'吉他','Electric Guitar':'電吉他','Acoustic Guitar':'木吉他','Chromatic Percussion':'有音高打擊樂',
  'Strings':'弦樂','Ensemble':'合奏','Brass':'銅管','Reed':'簧片樂器','Pipe':'管樂','Organ':'風琴','Synth Lead':'合成主奏',
  'Synth Pad':'合成鋪底','Violin':'小提琴','Cello':'大提琴','Flute':'長笛'};
const editButtons = [...document.querySelectorAll('[data-edit]')];
const repairActions = new Set(['boost_vocal_keep_rhythm', 'rebuild_rhythm_keep_vocal', 'rebuild_both', 'rebuild_piano']);
const roomCleanup = 'remove_piano_room';
const styles = {
  piano_solo: {name:'純鋼琴', hint:'適合原音本身是鋼琴演奏，優先保留原彈法。'},
  tsumugi_v2: {name:'動畫歌改編', hint:'適合想聽完整鋼琴改編，保留人聲旋律與和聲層次。'},
  groove_beta: {name:'Groove', hint:'適合比較主唱的收音，以及貝斯延音與反拍。'},
  anime_steady: {name:'動畫歌＋穩定伴奏（測試版）', hint:'沿用匹配的動畫版主旋律，搭配 Groove 的低音和節奏。'},
};
let supportedStyles = ['piano_solo', 'tsumugi_v2', 'groove_beta'];
const positions = new Map();
let jobUrl = '', activeId = '', duration = 0, peaks = [], tracks = [], selected = -1, mode = '';
let pendingTime = null, revision = -1, signature = null, activeJob = null;
let selecting = false, selection = null, singleNote = null, gesture = null, hitNotes = [];
const {followRoll} = elements;
let rollViewStart = null;
const rollPlayhead = document.getElementById('rollPlayhead');
let drawnWindow = null;
const {promptOpen, promptPanel, promptTitle, promptClose, promptRanges, promptBounds, promptStart, promptEnd,
  promptReview, promptText, promptCopy, promptMore, promptNotes, promptNotice, promptCopyNotice, promptCapture, promptCount,
  promptTypeTime, promptDone, promptCancel, promptFromRange, promptHint, promptSummary} = elements;
const promptSymptoms = [
  ['主旋律漏音', '比對原音的音節、輕聲起音與音高；標出哪幾個音漏掉。'],
  ['音高或調性不對', '檢查錯鍵、跳八度或轉調；保留原曲的和聲變化。'],
  ['節奏遲疑或搶拍', '找出落鍵太早或太晚的位置；保留原演奏的自然快慢及反拍。'],
  ['延音變成連點', '確認是同鍵真的重彈，還是原音只彈一次、尾音自然漸弱。'],
  ['音尾過短或斷句', '檢查原音仍在延續的音與真停頓，保留自然換氣和收音。'],
  ['快速或輕彈的音漏掉', '比對短音的次數、力度與先後；留意下降音和輕柔重彈。'],
  ['伴奏太空或太密', '分開檢查低音根音、長音與頓點，保留原來的律動。'],
  ['高音伴奏搶主旋律', '只檢查主旋律發聲時的競爭高音，保留無人聲段落與低音。'],
  ['殘響、碎音或八度雜音', '檢查是否有獨立起音，保護真八度、弱奏及踏板。'],
];
const promptSections = [];
let promptVoice = null;
const {completedActions, cropResult, regenerateResult} = elements;
const {removeSelectedEdge, keepSelected} = elements;
let completedActionsSupported = false;
let cropPending = false;
let auditionRange = null, previewSupported = false, previewSelectionSupported = false, previewBatch = false, styleRequestPending = false, midiSupported = false;
let jobControlsSupported = false;
let cacheSupported = false, cacheBusy = false, cacheCheckedAt = 0;
let cacheData = null, queueJobs = [], currentProgress = null;
const mixSettings = {balance:50, volume:0, muted:false, pianoTone:'yamaha'};
try {
  const saved = JSON.parse(localStorage.getItem('midi-studio-preview') || '{}');
  if (Number.isFinite(saved.balance)) mixSettings.balance = Math.max(0, Math.min(100, saved.balance));
  if (Number.isFinite(saved.volume)) mixSettings.volume = Math.max(-45, Math.min(6, saved.volume));
  mixSettings.muted = saved.muted === true;
  if (saved.pianoTone === 'classic') mixSettings.pianoTone = 'classic';
} catch {}
volume.value = mixSettings.volume;
let mixer = null;
let glowSupported = false, glowLiveSupported = false, glowSession = null;
let originalPlaying = false, midiPlaying = false, midiSynced = false;
let midiStarting = null, midiPlayFailed = false, syncTimer = null;
let failedYamahaSource = '';
let liveChunks = [], liveReady = false, liveResume = false;
const liveBuffers = new Map(), liveSources = new Map();
const resyncSkew = 0.100, driftRecoveryMs = 240;
let filteredSkew = 0, driftSince = null;
let lastRateUpdate = -Infinity;

function resetMidiDrift() {
  filteredSkew = 0;
  driftSince = null;
  lastRateUpdate = -Infinity;
  midiAudio.playbackRate = audio.playbackRate;
}
const gainFor = db => 10 ** (db / 20);

function isMidiOnly(job = activeJob) {
  return job?.workflow === 'midi_import' && !job.bound_audio_name;
}

function updateMixer() {
  const glowOn = glowSession?.enabled;
  const target = glowOn ? '混音' : 'MIDI';
  if (elements.balanceTarget.textContent !== target) elements.balanceTarget.textContent = target;
  const mix = balance.disabled ? 0 : Number(balance.value) / 100;
  const db = Number(volume.value);
  balance.style.setProperty('--fill', balance.value + '%');
  volume.style.setProperty('--fill', (db - Number(volume.min)) / (Number(volume.max) - Number(volume.min)) * 100 + '%');
  balance.setAttribute('aria-valuetext', '原音 ' + (100 - Number(balance.value)) + '%、' + target + ' ' + balance.value + '%');
  volumeDb.value = db === Number(volume.min) ? '−∞ dB' : (db > 0 ? '+' : '') + db + ' dB';
  volume.setAttribute('aria-valuetext', volumeDb.value);
  mute.setAttribute('aria-pressed', String(mixSettings.muted));

  const midiReady = glowOn ? glowSession.scheduled.size > 0 : liveReady || (midiSynced && !audio.paused && !audio.seeking && !midiAudio.paused &&
    !midiAudio.seeking && !midiAudio.ended);
  // The main player is also the transport for a standalone MIDI render.
  const originalGain = isMidiOnly() ? gainFor(15) : gainFor(-12) * (mix === 1 ? 0 :
    !audio.paused && !midiReady ? 1 : Math.cos(mix * Math.PI / 2));
  const mixGain = midiReady ? Math.sin(mix * Math.PI / 2) : 0;
  const midiGain = glowOn ? 0 : gainFor(15) * mixGain;
  const master = mixSettings.muted || db === Number(volume.min) ? 0 : gainFor(db);
  if (mixer) {
    for (const [node, target] of [[mixer.original, originalGain], [mixer.midi, midiGain],
                                 [mixer.glow, glowOn ? mixGain * gainFor(Number(elements.glowMaster.value)) : 0],
                                 [mixer.master, master]]) {
      const now = mixer.context.currentTime;
      node.gain.cancelScheduledValues(now);
      if ((node === mixer.midi || node === mixer.glow) && !midiReady) node.gain.setValueAtTime(0, now);
      else node.gain.setTargetAtTime(target, now, 0.015);
    }
  } else {
    const scale = 1 / Math.max(1, originalGain * master, midiGain * master);
    audio.volume = originalGain * master * scale;
    midiAudio.volume = midiGain * master * scale;
  }
}

function startMixer() {
  const Context = window.AudioContext || window.webkitAudioContext;
  if (Context && !mixer) {
    const context = new Context();
    const original = context.createGain(), midi = context.createGain(), master = context.createGain();
    const glow = context.createGain();
    const limiter = context.createDynamicsCompressor();
    limiter.threshold.value = -3;
    limiter.knee.value = 0;
    limiter.ratio.value = 20;
    limiter.attack.value = 0.003;
    limiter.release.value = 0.12;
    for (const [element, channel] of [[audio, original], [midiAudio, midi]]) {
      element.volume = 1;
      channel.gain.value = 0;
      context.createMediaElementSource(element).connect(channel).connect(master);
    }
    master.connect(limiter).connect(context.destination);
    glow.gain.value = 0;
    glow.connect(master);
    mixer = {context, original, midi, glow, master};
  }
  if (mixer?.context.state === 'suspended') void mixer.context.resume().catch(() => {});
  updateMixer();
}

function saveMix() {
  try { localStorage.setItem('midi-studio-preview', JSON.stringify(mixSettings)); } catch {}
  updateMixer();
}
balance.addEventListener('input', () => { mixSettings.balance = Number(balance.value); saveMix(); });
volume.addEventListener('input', () => { mixSettings.volume = Number(volume.value); saveMix(); });
mute.addEventListener('click', () => { mixSettings.muted = !mixSettings.muted; saveMix(); });
updateMixer();

function time(seconds) {
  seconds = Math.max(0, Math.floor(seconds || 0));
  return Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2,'0');
}

function waitTime(seconds) {
  const value = Math.max(0, Math.ceil(seconds));
  return value < 60 ? value + ' 秒' : Math.floor(value / 60) + ' 分 ' + value % 60 + ' 秒';
}

function updateProgressDetail() {
  const job = currentProgress;
  progressDetail.hidden = !job?.submitted_at || !['queued', 'running'].includes(job.state);
  if (progressDetail.hidden) return;
  const now = Date.now() / 1000;
  const parts = [job.started_at ? '轉譜已用 ' + waitTime(now - job.started_at)
    : '已等待／準備 ' + waitTime(now - job.submitted_at)];
  if (job.queue_position) parts.push('辨識佇列第 ' + job.queue_position + ' 位');
  if (job.cancel_requested) {
    parts.push('等待目前步驟停止');
  } else if (job.step_total > 0) {
    const done = Math.round(job.step_done), total = Math.round(job.step_total);
    parts.push('本階段 ' + done + ' / ' + total + ' ' + job.step_unit);
    if (job.step_done < job.step_total) {
      const sinceUpdate = Math.max(0, now - (job.step_at ?? now));
      const remaining = (job.step_total - job.step_done) / job.step_rate;
      parts.push(Number.isFinite(remaining) && sinceUpdate < remaining
        ? '本階段約剩 ' + waitTime(remaining - sinceUpdate) : '等候進度更新以估算時間');
    }
  } else if (job.stage_at && (job.state === 'running' || job.stage.startsWith('準備音訊'))) {
    const elapsed = Math.max(0, now - job.stage_at);
    parts.push('本階段已用 ' + waitTime(elapsed));
    if (job.velocity_limit && job.stage.endsWith('估算音符力度')) {
      parts.push('最多再等 ' + waitTime(Math.max(0, job.velocity_limit - elapsed)));
    } else {
      parts.push('尚無可估算的剩餘時間');
    }
  }
  progressDetail.textContent = parts.join(' · ');
}
setInterval(updateProgressDetail, 1000);

function cacheSize(bytes) {
  if (bytes < 1000) return bytes + ' B';
  if (bytes < 1e6) return (bytes / 1000).toFixed(1) + ' KB';
  if (bytes < 1e9) return (bytes / 1e6).toFixed(1) + ' MB';
  return (bytes / 1e9).toFixed(2) + ' GB';
}

const completedTime = new Intl.DateTimeFormat('sv-SE', {
  year:'numeric', month:'2-digit', day:'2-digit', hour:'2-digit', minute:'2-digit', hour12:false,
});

function songStamp(job) {
  if (!job.completed_at) return '';
  const updated = !!job.updated_at;
  const when = new Date((job.updated_at || job.completed_at) * 1000);
  return (updated ? '更新 ' : '') + completedTime.format(when) + ' · ' +
    ((updated ? job.updated_version : job.completed_version) || '版本未記錄');
}

function showRowCache(row) {
  const field = row.querySelector('.song-storage');
  const entry = cacheData?.jobs[row.dataset.id];
  field.hidden = !entry?.bytes;
  if (entry?.bytes) {
    const saved = row.dataset.saved === 'true' && cacheData.persistent && entry.saved_bytes;
    field.textContent = saved ? '已儲存 · ' + cacheSize(saved) : '暫存 · ' + cacheSize(entry.bytes);
    field.title = entry.temporary_bytes ? '另有可重建資料 ' + cacheSize(entry.temporary_bytes) : '';
  }
}

function showCache() {
  for (const row of songList.children) showRowCache(row);
  if (!cacheData || !cacheDialog.open) return;
  const selection = cacheTarget.value;
  cacheTarget.replaceChildren(new Option('全部歌曲', ''), ...queueJobs
    .filter(job => cacheData.jobs[job.id])
    .map(job => new Option(job.filename + ' · ' + (styles[job.workflow]?.name ?? '匯入 MIDI'), job.id)));
  if ([...cacheTarget.options].some(option => option.value === selection)) cacheTarget.value = selection;
  elements.cacheLocation.hidden = !cacheData.location;
  if (elements.cachePath.value !== (cacheData.location || '')) elements.cachePath.value = cacheData.location || '';
  elements.cacheHelp.textContent = cacheData.persistent
    ? '已完成的轉錄可在下次開啟時繼續播放與下載。清理只移除可重建資料，以及已從清單移除的歌曲檔案。'
    : '此視窗使用舊版的工作階段儲存，請從新版開啟本機歌曲庫。';
  cacheSummary.textContent = (cacheData.persistent ? '歌曲庫共 ' : '本次工作階段共 ') + cacheSize(cacheData.total_bytes) +
    ' · 長音樂共用來源 ' + cacheSize(cacheData.shared_bytes) +
    ' · 已移除歌曲檔案 ' + cacheSize(cacheData.removed_bytes);
  cacheList.replaceChildren(...queueJobs.filter(job => cacheData.jobs[job.id]).map(job => {
    const entry = cacheData.jobs[job.id];
    const row = document.createElement('li'), name = document.createElement('span'), size = document.createElement('span');
    name.textContent = job.filename + ' · ' + (styles[job.workflow]?.name ?? '匯入 MIDI');
    const saved = job.state === 'done' && cacheData.persistent && entry.saved_bytes;
    size.textContent = (saved ? '已儲存 ' + cacheSize(saved) : '暫存 ' + cacheSize(entry.bytes)) +
      (entry.busy ? ' · 處理中' : entry.cleanable_bytes ? ' · 可清理 ' + cacheSize(entry.cleanable_bytes) : '');
    row.append(name, size);
    return row;
  }));
  updateCleanButton();
}

function updateCleanButton() {
  const entry = cacheData?.jobs[cacheTarget.value];
  cleanCache.disabled = cacheBusy || !cacheData || (cacheTarget.value
    ? !entry?.cleanable_bytes
    : !cacheData.removed_cleanable_bytes && !Object.values(cacheData.jobs).some(job => job.cleanable_bytes));
}

async function refreshCache(clean = false) {
  if (cacheBusy) return;
  cacheBusy = true;
  cacheCheckedAt = Date.now();
  updateCleanButton();
  if (clean) cacheMessage.textContent = '正在清理可重建暫存…';
  const target = clean && cacheTarget.value ? '?job=' + encodeURIComponent(cacheTarget.value) : '';
  try {
    cacheData = await fetchJson('/session-cache' + target, clean ? {method:'POST', headers:localPost} : undefined);
    if (clean) cacheMessage.textContent = '已清除 ' + cacheData.files_removed + ' 個檔案' +
      (cacheData.skipped ? ' · 有處理中或使用中的暫存已跳過' : '');
    showCache();
  } catch (err) {
    if (cacheDialog.open) cacheMessage.textContent = err.message;
  } finally {
    cacheBusy = false;
    updateCleanButton();
  }
}

openCache.addEventListener('click', () => {
  cacheMessage.textContent = '';
  cacheDialog.showModal();
  showCache();
  void refreshCache();
});
cacheTarget.addEventListener('change', updateCleanButton);
elements.cachePath.addEventListener('focus', () => elements.cachePath.select());
cleanCache.addEventListener('click', () => void refreshCache(true));
function currentPosition() { return Math.min(duration, pendingTime ?? audio.currentTime); }
function showError(message) {
  status.hidden = false;
  error.hidden = false;
  error.textContent = message;
}
function setMidiSynced(next) {
  if (midiSynced === next) return;
  midiSynced = next;
  updateMixer();
}
function stopLive() {
  for (const source of liveSources.values()) source.stop();
  liveSources.clear();
  if (liveReady) {
    liveReady = false;
    updateMixer();
  }
}

function loadLiveChunk(index) {
  if (liveBuffers.has(index)) return;
  const url = jobUrl;
  const entry = {};
  liveBuffers.set(index, entry);
  fetch(url + '/live/' + index).then(response => {
    if (!response.ok) throw Error(response.status);
    return response.arrayBuffer();
  }).then(data => mixer.context.decodeAudioData(data)).then(buffer => {
    if (url === jobUrl && liveBuffers.get(index) === entry) {
      entry.buffer = buffer;
      syncLive();
    }
  }).catch(() => {
    if (liveBuffers.get(index) === entry) liveBuffers.delete(index);
  });
}

function syncLive(force = false) {
  if (force || audio.paused || audio.seeking || !originalPlaying) stopLive();
  if (!mixer || audio.paused || audio.seeking || !originalPlaying) return;
  const position = currentPosition(), limit = liveChunks.at(-1);
  if (position >= limit) {
    if (Number(balance.value) > 0) {
      liveResume = true;
      audio.pause();
      seekTo(limit);
      updateLiveNotice();
    }
    return;
  }

  const now = mixer.context.currentTime;
  const current = liveChunks.findIndex(end => position < end);
  for (const index of liveBuffers.keys()) {
    if (index < current - 1 || index > current + 1) liveBuffers.delete(index);
  }
  for (const index of [current, current + 1]) {
    if (index >= liveChunks.length) continue;
    loadLiveChunk(index);
    const buffer = liveBuffers.get(index)?.buffer;
    if (!buffer || liveSources.has(index)) continue;
    const start = liveChunks[index - 1] ?? 0;
    const offset = Math.max(0, position - start);
    const remaining = Math.min(liveChunks[index] - start, buffer.duration) - offset;
    if (remaining <= 0) continue;
    const source = mixer.context.createBufferSource();
    source.buffer = buffer;
    source.connect(mixer.midi);
    source.start(now + Math.max(0, start - position), offset, remaining);
    liveSources.set(index, source);
    source.onended = () => {
      if (liveSources.get(index) === source) liveSources.delete(index);
    };
  }
  const next = liveSources.has(current);
  if (next !== liveReady) {
    liveReady = next;
    updateMixer();
  }
}

function updateLiveNotice() {
  liveNotice.hidden = !liveChunks.length;
  if (!liveNotice.hidden) liveNotice.textContent = '已辨識至 ' + time(liveChunks.at(-1)) +
    (liveResume ? ' · 等待下一段，完成後繼續播放' : ' · 可試聽，後續音符仍在辨識中');
}

function syncMidi(force = false) {
  if (glowSession?.enabled) {
    syncGlowLive(force);
    return;
  }
  if (liveChunks.length) {
    syncLive(force);
    return;
  }
  const limit = midiAudio.duration;
  if (!midiAudio.getAttribute('src') || !Number.isFinite(limit) || midiAudio.error) {
    setMidiSynced(false);
    return;
  }
  // The original audio is the transport clock. Both tracks may finish a seek at different times.
  const target = Math.min(pendingTime ?? audio.currentTime, limit);
  const skew = target - midiAudio.currentTime;
  const ready = originalPlaying && !audio.paused && !audio.ended && !audio.seeking &&
    audio.readyState >= 3 && target < limit;
  if (!ready) {
    setMidiSynced(false);
    midiAudio.pause();
    resetMidiDrift();
    if (force && !midiAudio.seeking && Math.abs(skew) > 0.005) midiAudio.currentTime = target;
    return;
  }
  if (midiAudio.seeking) {
    setMidiSynced(false);
    return;
  }
  // The media clocks update independently. Firefox can briefly report tens of
  // milliseconds of skew even while both streams are playing continuously.
  const now = performance.now();
  if (Math.abs(skew) >= resyncSkew) driftSince ??= now;
  else driftSince = null;
  if (midiAudio.ended || (driftSince !== null && (force || now - driftSince >= driftRecoveryMs))) {
    setMidiSynced(false);
    resetMidiDrift();
    midiAudio.currentTime = target;
    return;
  }
  if (midiAudio.paused) {
    setMidiSynced(false);
    if (midiStarting || midiPlayFailed || midiAudio.readyState < 3) return;
    const attempt = midiAudio.play();
    midiStarting = attempt;
    attempt.catch(err => {
      if (midiStarting === attempt && err.name !== 'AbortError' && mode) {
        midiPlayFailed = true;
        showError('MIDI 試聽暫時無法播放。');
      }
    }).finally(() => {
      if (midiStarting === attempt) midiStarting = null;
    });
    return;
  }
  setMidiSynced(midiPlaying && midiAudio.readyState >= 3);
  filteredSkew = filteredSkew * .80 + skew * .20;
  const correction = Math.abs(filteredSkew) < .012 ? 0 :
    Math.max(-.025, Math.min(.025, Math.round(filteredSkew * 200) / 200));
  const rate = audio.playbackRate * (1 + correction);
  // Frequent rate writes make the browser repeatedly reconfigure audio stretching.
  if (midiAudio.playbackRate !== rate && now - lastRateUpdate >= 250) {
    midiAudio.playbackRate = rate;
    lastRateUpdate = now;
  }
}
function loopBounds() {
  if (!loopRange.checked) return null;
  return promptPanel.hidden ? selection : promptSections.length === 1 ? promptSections[0].bounds : null;
}
function playAudio() {
  if (glowLiveSupported && glowSession && !glowSession.enabled && !glowSession.bypass &&
      !glowSession.initializing && !beforeEdit.checked && Number(balance.value) > 0 &&
      glowSession.packageResult?.state !== 'working') {
    beginGlow(glowSession, true);
    if (glowSession.enabled) return;
  }
  if (activeJob?.preview_range && duration) {
    if (currentPosition() >= duration - 0.01) seekTo(0);
    auditionRange = {start:0, end:duration};
  }
  startMixer();
  midiPlayFailed = false;
  audio.play().catch(err => { if (err.name !== 'AbortError') showError('目前無法播放，請重新按下播放。'); });
}
let previewExtension = 'mp3';

function chooseMode(next) {
  if (!jobUrl) return;
  mode = next;
  const canCompare = activeJob?.previous_modes?.includes(next);
  beforeLabel.hidden = !canCompare;
  if (!canCompare) beforeEdit.checked = false;
  compareHint.hidden = !beforeEdit.checked;
  const version = revision - Number(beforeEdit.checked);
  const midiOnly = isMidiOnly();
  const purePiano = activeJob?.workflow === 'piano_solo' && next === 'piano' &&
    typeof activeJob.yamaha_preview === 'boolean';
  const yamaha = purePiano && activeJob.yamaha_preview ? jobUrl + '/piano-yamaha.' + previewExtension + '?v=' + version : '';
  const yamahaFailed = yamaha && failedYamahaSource === yamaha;
  const useYamaha = yamaha && !yamahaFailed && mixSettings.pianoTone === 'yamaha';
  const source = next && !midiOnly ? (useYamaha ? yamaha : jobUrl + '/' + next + '.' + previewExtension + '?v=' + version) : null;
  pianoToneControl.hidden = !purePiano;
  pianoTone.disabled = !yamaha;
  pianoTone.value = useYamaha ? 'yamaha' : 'classic';
  if (purePiano && (!yamaha || yamahaFailed) && mixSettings.pianoTone === 'yamaha') {
    pianoToneNotice.textContent = yamahaFailed ? 'Yamaha 音色暫時無法播放，已切回舊音色。' :
      'Yamaha 音色尚未安裝，先使用舊音色。重新啟動可重試下載。';
    pianoToneNotice.hidden = false;
  } else if (source !== midiAudio.getAttribute('src')) {
    pianoToneNotice.textContent = useYamaha ? '正在準備 Yamaha 試聽…' : '';
    pianoToneNotice.hidden = !useYamaha;
  }
  noteTextLink.hidden = !next || !activeJob?.note_text_available;
  if (!noteTextLink.hidden) noteTextLink.href = jobUrl + '/' + next + '.txt?v=' + revision;
  if (source !== midiAudio.getAttribute('src')) {
    midiPlaying = false;
    midiStarting = null;
    midiPlayFailed = false;
    setMidiSynced(false);
    midiAudio.pause();
    resetMidiDrift();
    if (source) midiAudio.src = source;
    else {
      midiAudio.removeAttribute('src');
      midiAudio.load();
    }
  }
  if (midiOnly) balance.value = '100';
  else if (!next) balance.value = '0';
  else if (balance.disabled) balance.value = mixSettings.balance;
  previewMode.disabled = !next;
  balance.disabled = !next || midiOnly;
  balance.closest('.mix-control').hidden = midiOnly;
  if (next) previewMode.value = next;
  updatePromptText();
  updateMixer();
}
midiAudio.addEventListener('loadedmetadata', () => {
  if (midiAudio.getAttribute('src')?.includes('/piano-yamaha.')) pianoToneNotice.hidden = true;
  syncMidi(true);
});
midiAudio.addEventListener('error', () => {
  setMidiSynced(false);
  const source = midiAudio.getAttribute('src');
  if (source?.includes('/piano-yamaha.')) {
    failedYamahaSource = source;
    chooseMode(mode);
  } else if (source) showError('MIDI 試聽暫時無法播放。');
});
for (const event of ['canplay','seeked']) {
  midiAudio.addEventListener(event, () => syncMidi());
}
midiAudio.addEventListener('playing', () => {
  midiPlaying = !midiAudio.paused;
  syncMidi();
});
for (const event of ['pause','waiting','ended','emptied']) {
  midiAudio.addEventListener(event, () => {
    midiPlaying = false;
    setMidiSynced(false);
  });
}
midiAudio.addEventListener('seeking', () => {
  resetMidiDrift();
  setMidiSynced(false);
});
audio.addEventListener('loadedmetadata', () => {
  if (pendingTime !== null) audio.currentTime = Math.min(pendingTime, audio.duration);
  pendingTime = null;
  syncMidi(true);
  updatePosition();
});
audio.addEventListener('playing', () => {
  originalPlaying = !audio.paused;
  if (originalPlaying && syncTimer === null) syncTimer = setInterval(() => {
    if (!finishAudition()) {
      syncMidi();
      positionRollPlayhead();
    }
  }, 32);
  syncMidi(true);
});
audio.addEventListener('seeked', () => syncMidi(true));
audio.addEventListener('seeking', () => syncMidi(true));
audio.addEventListener('waiting', () => {
  originalPlaying = false;
  syncMidi();
});
for (const event of ['pause','ended','emptied']) {
  audio.addEventListener(event, () => {
    originalPlaying = false;
    clearInterval(syncTimer);
    syncTimer = null;
    syncMidi(true);
  });
}
play.addEventListener('click', () => {
  if (liveResume) {
    liveResume = false;
    updateLiveNotice();
    return;
  }
  if (!audio.paused) { audio.pause(); syncMidi(true); return; }
  const loop = loopBounds();
  if (loop && (currentPosition() < loop[0] || currentPosition() >= loop[1])) {
    seekTo(loop[0]);
  }
  playAudio();
});
previewMode.addEventListener('change', () => chooseMode(previewMode.value));
pianoTone.addEventListener('change', () => {
  mixSettings.pianoTone = pianoTone.value;
  failedYamahaSource = '';
  saveMix();
  chooseMode(mode);
});
beforeEdit.addEventListener('change', () => {
  if (glowSession?.enabled) finishGlowLive(glowSession, '已切回一般試聽，可比較編修前後。');
  chooseMode(mode);
});
function seekTo(value) {
  if (seek.disabled) return;
  value = Math.max(0, Math.min(duration, value));
  if (pendingTime !== null) pendingTime = value;
  else if (Number.isFinite(audio.duration)) audio.currentTime = Math.min(audio.duration, value);
  syncMidi(true);
  updatePosition();
}
function finishAudition() {
  if (!auditionRange || (!audio.ended && currentPosition() < auditionRange.end)) return false;
  const start = auditionRange.start;
  auditionRange = null;
  audio.pause();
  seekTo(start);
  return true;
}
function followPlayback() {
  rollViewStart = null;
  followRoll.hidden = true;
}
seek.addEventListener('input', () => {
  followPlayback();
  seekTo(Number(seek.value));
});
zoom.addEventListener('change', () => {
  followPlayback();
  updatePosition();
});
followRoll.addEventListener('click', () => {
  followPlayback();
  zoom.focus({preventScroll:true});
  updatePosition();
});
for (const event of ['play','pause','ended','timeupdate']) {
  audio.addEventListener(event, () => {
    if ((event === 'timeupdate' || event === 'ended') && finishAudition()) return;
    const loop = loopBounds();
    if (event === 'timeupdate' && !audio.paused && loop && currentPosition() >= loop[1]) {
      seekTo(loop[0]);
    }
    if (event === 'ended' && loop) {
      seekTo(loop[0]);
      playAudio();
    }
    play.toggleAttribute('data-playing', !audio.paused);
    play.setAttribute('aria-label', audio.paused ? '播放' : '暫停');
    updatePosition(event === 'timeupdate' && !audio.paused);
  });
}

function surface(canvas) {
  const {width, height} = canvas.getBoundingClientRect();
  const ratio = window.devicePixelRatio || 1;
  const pixels = [Math.round(width * ratio), Math.round(height * ratio)];
  if (canvas.width !== pixels[0] || canvas.height !== pixels[1]) [canvas.width, canvas.height] = pixels;
  const ctx = canvas.getContext('2d');
  ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
  ctx.clearRect(0, 0, width, height);
  return {ctx, width, height};
}
function windowRange() {
  if (!duration) return {start:0, size:60};
  const size = Math.min(Number(zoom.value) || duration, duration);
  const start = Math.min(rollViewStart ?? Math.floor(currentPosition() / size) * size, duration - size);
  return {start, size};
}
roll.addEventListener('wheel', event => {
  if (zoom.disabled || event.ctrlKey || event.metaKey) return;
  const horizontal = Math.abs(event.deltaX) > Math.abs(event.deltaY);
  if (!horizontal && !event.shiftKey) return;
  const {start, size} = windowRange();
  if (size >= duration) return;
  const delta = horizontal ? event.deltaX : event.deltaY;
  const width = Math.max(1, roll.clientWidth - 43);
  const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? width : 1;
  if (!delta) return;
  event.preventDefault();
  if (gesture?.canvas === roll) return;
  const next = Math.max(0, Math.min(duration - size, start + delta * scale / width * size));
  if (next === start) return;
  rollViewStart = next;
  followRoll.hidden = false;
  drawRoll();
  drawStemRoll();
}, {passive:false});
function drawWave() {
  const {ctx, width, height} = surface(wave);
  ctx.fillStyle = canvasColors.grid;
  ctx.fillRect(0, height / 2, width, 1);
  if (!peaks.length && !duration) return;
  const position = currentPosition();
  const fraction = duration ? position / duration : 0;
  const step = width / peaks.length;
  const gain = Math.max(.15, ...peaks);
  const played = Math.min(peaks.length, Math.floor(fraction * peaks.length) + 1);
  for (const [first, last, color] of [[0, played, canvasColors.wavePlayed], [played, peaks.length, canvasColors.waveUnplayed]]) {
    ctx.fillStyle = color;
    ctx.beginPath();
    for (let i = first; i < last; i++) {
      const amplitude = Math.max(1, peaks[i] / gain * (height - 9));
      ctx.rect(i * step, (height - amplitude) / 2, Math.max(1, step * .75), amplitude);
    }
    ctx.fill();
  }
  drawSelection(ctx, height, sec => sec / duration * width, 0, duration);
  ctx.fillStyle = canvasColors.cursor;
  ctx.fillRect(fraction * (width - 1), 0, 1.5, height);
}
function drawRoll() {
  const {ctx, width, height} = surface(roll);
  hitNotes = [];
  const pickingNotes = promptPanel.hidden && (selecting || advancedEdit.open);
  const keyboard = 43, top = 24, area = width - keyboard;
  const {start, size} = windowRange();
  const active = selected < 0 ? tracks : [tracks[selected]];
  let low = 48, high = 83;
  if (active.length) {
    low = 127;
    high = 0;
    for (const track of active) for (const [, , key] of track.notes) {
      low = Math.min(low, key);
      high = Math.max(high, key);
    }
    const margin = Math.max(2, Math.ceil((22 - (high - low)) / 2));
    low = Math.max(0, low - margin);
    high = Math.min(127, high + margin);
  }
  const rowHeight = (height - top) / (high - low + 1);
  const xAt = seconds => keyboard + (seconds - start) / size * area;
  const yAt = key => top + (high - key) * rowHeight;
  ctx.font = rulerFont;
  ctx.textBaseline = 'middle';
  ctx.fillStyle = canvasColors.ruler;
  ctx.fillRect(0, 0, width, top);
  for (let key = low; key <= high; key++) {
    const black = [1,3,6,8,10].includes(key % 12);
    const y = yAt(key);
    ctx.fillStyle = black ? canvasColors.blackRow : canvasColors.row;
    ctx.fillRect(keyboard, y, area, rowHeight);
    ctx.fillStyle = black ? canvasColors.blackKey : canvasColors.key;
    ctx.fillRect(0, y, keyboard - (black ? 10 : 1), Math.max(1,rowHeight - .6));
    ctx.fillStyle = canvasColors.octave;
    if (key % 12 === 0) {
      ctx.fillRect(keyboard, y + rowHeight, area, 1);
    }
  }
  // Draw labels after every key so compact rows cannot paint over the text.
  for (let key = Math.ceil(low / 12) * 12; key <= high; key += 12) {
    const y = Math.max(top + 7, Math.min(height - 7, yAt(key) + rowHeight / 2));
    const label = 'C' + (key / 12 - 1);
    ctx.fillStyle = canvasColors.key;
    ctx.fillRect(0, y - 7, ctx.measureText(label).width + 8, 14);
    ctx.fillStyle = canvasColors.keyLabel;
    ctx.fillText(label, 4, y);
  }
  const step = [1,2,5,10,15,30,60,120,300,600].find(n => n >= size / Math.max(2, Math.floor(area / 70))) || 900;
  for (let second = Math.ceil(start / step) * step; second < start + size; second += step) {
    const x = xAt(second);
    ctx.fillStyle = canvasColors.grid;
    ctx.fillRect(x, top, 1, height - top);
    ctx.fillStyle = canvasColors.time;
    if (duration) {
      const label = time(second);
      if (x + 5 + ctx.measureText(label).width <= width) ctx.fillText(label, x + 5, 12);
    }
  }
  drawSelection(ctx, height, xAt, start, start + size);
  for (const track of active) {
    for (const note of track.notes) {
      const [from, to, key] = note;
      if (to <= start || from >= start + size) continue;
      ctx.fillStyle = promptPanel.hidden && singleNote?.note === note ? canvasColors.selectionEdge : track.color;
      const x = xAt(Math.max(start, from));
      const length = xAt(Math.min(start + size, to)) - x;
      const y = yAt(key) + rowHeight * .17;
      const noteWidth = Math.max(2, length), noteHeight = Math.max(2, rowHeight * .66);
      ctx.fillRect(x, y, noteWidth, noteHeight);
      if (pickingNotes) hitNotes.push({x, y, width:noteWidth, height:noteHeight, note, program:track.program});
    }
  }
  drawnWindow = {start, size, width, keyboard};
  positionRollPlayhead();
}
function positionRollPlayhead() {
  if (!drawnWindow) return;
  const {start, size, width, keyboard} = drawnWindow;
  const pos = currentPosition();
  rollPlayhead.hidden = !duration || pos < start || pos > start + size;
  if (!rollPlayhead.hidden) {
    const x = keyboard + (pos - start) * (width - keyboard) / size;
    rollPlayhead.style.transform = 'translateX(' + Math.min(width - 1, x) + 'px)';
  }
}
function updatePosition(playing = false) {
  const position = currentPosition();
  seek.value = position;
  const elapsed = time(position), total = time(duration);
  if (elements.clockPosition.textContent !== elapsed) elements.clockPosition.textContent = elapsed;
  if (elements.clockDuration.textContent !== total) elements.clockDuration.textContent = total;
  drawWave();
  const {start, size} = windowRange();
  if (playing === true && drawnWindow?.start === start && drawnWindow.size === size) positionRollPlayhead();
  else drawRoll();
  drawStemRoll();
}

function drawSelection(ctx, height, xAt, start, endAt) {
  const regions = promptPanel.hidden ? [gesture?.range || selection] : promptSections.map(region => region.bounds);
  if (!promptPanel.hidden && gesture?.range) regions.push(gesture.range);
  ctx.fillStyle = canvasColors.selection;
  ctx.strokeStyle = canvasColors.selectionEdge;
  for (const range of regions) {
    if (!range || range[1] <= start || range[0] >= endAt) continue;
    const x = xAt(Math.max(start, range[0]));
    const width = xAt(Math.min(endAt, range[1])) - x;
    ctx.fillRect(x, 0, width, height);
    ctx.strokeRect(x + .5, .5, Math.max(1, width - 1), height - 1);
  }
}
function setSelection(a, b, picked = null) {
  const clamp = time => Math.min(Math.floor(duration * 10000) / 10000, Math.max(0, time));
  selection = [clamp(Math.min(a, b)), clamp(Math.max(a, b))];
  singleNote = picked;
  rangeStart.value = selection[0].toFixed(4);
  rangeEnd.value = selection[1].toFixed(4);
  if (picked) {
    editScope.value = picked.program;
    addPitch.value = picked.note[2];
  }
  selectionInfo.textContent = picked ? '已選取音高 ' + picked.note[2] + ' 的單顆音符。'
    : '選取 ' + (selection[1] - selection[0]).toFixed(2) + ' 秒。';
  updateRepairControls();
  updatePosition();
}
for (const input of [rangeStart, rangeEnd]) {
  input.addEventListener('input', () => {
    singleNote = null;
    const a = rangeStart.valueAsNumber, b = rangeEnd.valueAsNumber;
    selection = Number.isFinite(a) && Number.isFinite(b) && b > a && a >= 0 && a < duration ? [a, Math.min(duration, b)] : null;
    updateRepairControls();
    updatePosition();
  });
}
function toggleSelection(next) {
  selecting = next;
  selectRange.setAttribute('aria-pressed', String(next));
  for (const canvas of [wave, roll]) canvas.classList.toggle('selecting', next || !promptPanel.hidden);
  drawRoll();
}
function updatePromptText() {
  if (promptPanel.hidden || !activeJob) return;
  if (!promptSections.length) {
    promptText.value = promptCopyNotice.textContent = '';
    return;
  }
  const job = activeJob;
  const version = job.updated_version || job.completed_version || '未記錄';
  const style = styles[job.workflow]?.name || (job.workflow === 'midi_import' ? '匯入 MIDI' : job.workflow);
  const midiLabel = job.workflow === 'midi_import' ? '匯入的 MIDI 原檔' : previewMode.selectedOptions[0]?.textContent;
  const offset = job.preview_range?.[0] ?? 0;
  const scope = job.preview_range ? '試聽片段，從 0:00 起算，括號為此來源內的換算時間'
    : job.is_segment || job.result_kind === 'crop' ? '裁切或分段後的工作區，從 0:00 起算' : '目前工作區，從 0:00 起算';
  const times = range => range.map(longTimestamp).join('–');
  const lines = promptSections.flatMap(({bounds, symptoms, custom, customText}, i) => {
    const issues = [...symptoms].sort((a, b) => a - b).map(index => promptSymptoms[index].join('｜'));
    if (custom && customText.trim()) issues.push('自訂問題｜' + customText.trim().replace(/\n/g, '\n     '));
    if (!issues.length) issues.push('請依原音與轉譜結果診斷此段。');
    return [
      `${i + 1}. ${times(bounds)}${job.preview_range ? '（來源 ' + times(bounds.map(time => time + offset)) + '）' : ''}`,
      ...issues.map(issue => '   - ' + issue),
    ];
  });
  const text = [
    '請協助我核對 MIDI Studio 的轉譜結果，並針對下列段落提出或實作局部修正。',
    '曲目：' + job.filename,
    '分析方式：' + style + ' · MIDI：' + midiLabel,
    '產出版本：' + version + ' · 編修版本：' + job.revision + ' · 時間基準：' + scope,
    ...(isMidiOnly(job) ? ['目前只匯入 MIDI，尚未綁定原音。請先指出需要的原音素材。'] : []),
    ...(beforeEdit.checked ? ['目前正試聽編修前版本；下載的 MIDI/TXT 為上方標示的最新版。'] : []),
    '', '需要核對的段落', ...lines, '',
    '請先對照我提供的原音與 MIDI 或音符 TXT。有檔案或資訊不足時，先說明需要哪些素材。保留已正確的段落、其他分析模式與原有操作。先用同段原音、舊版與新版回測，列出實際修改的音高、起音、時值或伴奏，確認有改善再擴大範圍。',
    '若需要改程式，請讀取我提供的 MIDI Studio 專案或 GitHub 連結，只改有證據的規則並驗證回歸。來源檔案和專案可另外附上。',
    ...(promptNotes.value.trim() ? ['', '我的補充', promptNotes.value.trim()] : []),
  ].join('\n');
  if (text !== promptText.value) {
    promptText.value = text;
    promptText.scrollTop = 0;
    promptCopyNotice.textContent = '';
  }
}
function releasePromptMic(session) {
  clearTimeout(session.timer);
  session.stream?.getTracks().forEach(track => track.stop());
}
function finishPromptRecording(session) {
  if (session.recorder.state !== 'recording') return;
  session.button.disabled = true;
  session.recorder.stop();
  releasePromptMic(session);
}
function cancelPromptVoice(region = promptVoice?.region) {
  if (!promptVoice || promptVoice.region !== region) return;
  const session = promptVoice;
  promptVoice = null;
  promptCopy.disabled = !promptSections.length;
  promptMore.disabled = false;
  session.controller.abort();
  if (session.recorder?.state === 'recording') session.recorder.stop();
  releasePromptMic(session);
  session.button.disabled = false;
  session.button.textContent = '語音輸入';
  session.notice.textContent = '';
}
window.addEventListener('pagehide', () => cancelPromptVoice());

function bindPromptVoice(region, input, button, notice) {
  button.addEventListener('click', async () => {
    if (promptVoice?.region === region) {
      if (promptVoice.recorder?.state === 'recording') {
        finishPromptRecording(promptVoice);
      } else cancelPromptVoice(region);
      return;
    }
    if (promptVoice) {
      notice.textContent = '請先完成正在進行的語音輸入。';
      return;
    }
    if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
      notice.textContent = '目前無法開啟麥克風。請用本機工作區網址開啟，或直接輸入文字。';
      return;
    }
    if (input.value.length >= input.maxLength - 1) {
      notice.textContent = '這段說明已接近字數上限，請先縮短內容。';
      return;
    }
    const session = {region, button, notice, controller:new AbortController()};
    const chunks = [];
    promptVoice = session;
    promptCopy.disabled = promptMore.disabled = true;
    button.textContent = '取消錄音';
    notice.textContent = '正在等待麥克風權限…';
    try {
      session.stream = await navigator.mediaDevices.getUserMedia({audio:true});
      if (promptVoice !== session) {
        releasePromptMic(session);
        return;
      }
      const format = ['audio/ogg;codecs=opus', 'audio/webm;codecs=opus', 'audio/mp4']
        .find(type => MediaRecorder.isTypeSupported(type));
      const recorder = new MediaRecorder(session.stream, format ? {mimeType:format} : undefined);
      session.recorder = recorder;
      recorder.addEventListener('dataavailable', event => { if (event.data.size) chunks.push(event.data); });
      recorder.addEventListener('error', () => {
        if (promptVoice !== session) return;
        cancelPromptVoice(region);
        notice.textContent = '錄音中斷，請再試一次。';
      });
      recorder.addEventListener('stop', async () => {
        releasePromptMic(session);
        if (promptVoice !== session) return;
        button.disabled = true;
        button.textContent = '辨識中…';
        notice.textContent = '正在本機轉成文字，首次使用需要下載語音模型。';
        let message;
        try {
          if (!chunks.length) throw new Error('沒有收到錄音，請再說一次。');
          const body = new Blob(chunks, {type:recorder.mimeType || chunks[0].type});
          const {text} = await fetchJson('/prompt-dictation', {
            method:'POST', headers:localPost, body, signal:session.controller.signal,
          });
          if (promptVoice !== session) return;
          const prefix = input.value ? input.value + '\n' : '';
          input.value = (prefix + text).slice(0, input.maxLength);
          input.dispatchEvent(new Event('input'));
          input.focus({preventScroll:true});
          input.setSelectionRange(input.value.length, input.value.length);
          message = prefix.length + text.length > input.maxLength
            ? '已加入文字。這段說明已達字數上限。' : '已加入語音文字，可以再編輯。';
        } catch (error) {
          message = error.message;
        } finally {
          if (promptVoice === session) {
            cancelPromptVoice(region);
            notice.textContent = message;
          }
        }
      }, {once:true});
      audio.pause();
      recorder.start();
      button.textContent = '停止並轉文字';
      notice.textContent = '正在錄音，每次最多 30 秒。';
      session.timer = setTimeout(() => finishPromptRecording(session), 30000);
    } catch (error) {
      if (promptVoice !== session) return;
      cancelPromptVoice(region);
      if (['NotAllowedError','SecurityError'].includes(error.name)) {
        notice.textContent = '麥克風未獲授權。可在網址列的網站權限中允許麥克風。';
      } else if (error.name === 'NotFoundError') {
        notice.textContent = '找不到麥克風，請確認裝置已連接。';
      } else notice.textContent = '無法開始錄音，請確認麥克風可用後再試。';
    }
  });
}
const reviewPlayer = new Audio();
let reviewSession, reviewPlayback = 0;
function stopReview() {
  reviewPlayback++;
  reviewPlayer.pause();
  if (reviewPlayer.src) URL.revokeObjectURL(reviewPlayer.src);
  reviewPlayer.removeAttribute('src');
}
audio.addEventListener('play', stopReview);
function clearReview() {
  stopReview();
  reviewSession = null;
  elements.reviewScan.disabled = false;
  elements.reviewRows.replaceChildren();
  elements.reviewApply.hidden = true;
  elements.reviewStatus.textContent = '';
}
function reviewPost(data) {
  return {method:'POST', headers:{'X-MIDI-Studio':'1','Content-Type':'application/json'}, body:JSON.stringify(data)};
}
function reviewPitch(p) {
  return ['C','C♯','D','D♯','E','F','F♯','G','G♯','A','A♯','B'][p%12] + (Math.floor(p/12)-1);
}
async function auditionReview(session, item, mode) {
  audio.pause();
  stopReview();
  const token = reviewPlayback;
  const indices = [...session.selected];
  if (mode === 'after' && !indices.includes(item.index)) indices.push(item.index);
  elements.reviewStatus.textContent = '準備試聽…';
  try {
    const response = await fetch(session.url+'/review', reviewPost({...session.data, mode, index:item.index, indices}));
    if (!response.ok) throw new Error((await response.json()).error);
    const clip = await response.blob();
    if (token !== reviewPlayback) return;
    reviewPlayer.src = URL.createObjectURL(clip);
    await reviewPlayer.play();
    if (token === reviewPlayback) elements.reviewStatus.textContent = longTimestamp(item.start) + ' · ' +
      ({original:'原音', before:'目前鋼琴', after:'暫時移除此音及已勾選音符，尚未儲存'})[mode];
  } catch (err) {
    if (token === reviewPlayback) elements.reviewStatus.textContent = err.message;
  }
}
elements.reviewScan.onclick = async () => {
  clearReview();
  const session = reviewSession = {url:jobUrl, data:{revision, ranges:promptSections.map(s=>s.bounds)}, selected:new Set()};
  const {reviewStatus,reviewApply,reviewScan,reviewRows} = elements;
  reviewScan.disabled = true;
  reviewStatus.textContent = '正在比對相似樂句…';
  try {
    const {candidates} = await fetchJson(session.url+'/review', reviewPost(session.data));
    if (session !== reviewSession) return;
    reviewStatus.textContent = candidates.length ? '列出 '+candidates.length+' 顆候選音（最多 24 顆），未勾選的音會保留。' : '沒有找到足夠相似的可疑音，已保留原譜。';
    for (const item of candidates) {
      const row = document.createElement('div'), label = document.createElement('label');
      row.className = 'prompt-range';
      const box = document.createElement('input');
      box.type = 'checkbox';
      box.onchange = () => {
        stopReview();
        if (box.checked) session.selected.add(item.index); else session.selected.delete(item.index);
        reviewApply.hidden = !session.selected.size;
        reviewApply.textContent = '移除勾選的 '+session.selected.size+' 顆音並儲存';
        reviewStatus.textContent = '套用後可復原上一次編修。';
      };
      label.append(box, ' 移除 '+reviewPitch(item.pitch)+' · '+longTimestamp(item.start)+' · '+item.ms+' ms');
      const reason = document.createElement('span');
      reason.className = 'quiet';
      reason.textContent = '比同時的 '+reviewPitch(item.anchor)+' 弱 '+Math.abs(item.db)+' dB，對照 '+longTimestamp(item.reference)+' 的 MIDI 沒有此音。';
      const buttons = document.createElement('div');
      buttons.className = 'edit-row';
      for (const [mode,name] of [['original','原音'],['before','目前鋼琴'],['after','試移除此音']]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = name;
        button.onclick = () => auditionReview(session,item,mode);
        buttons.append(button);
      }
      row.append(label,reason,buttons);
      reviewRows.append(row);
    }
  } catch (err) {
    if (session === reviewSession) reviewStatus.textContent = err.message;
  } finally {
    if (session === reviewSession) reviewScan.disabled = false;
  }
};
elements.reviewApply.onclick = async () => {
  const session = reviewSession;
  if (!session?.selected.size || session.url !== jobUrl || revision !== session.data.revision || promptVoice) return;
  const indices = [...session.selected];
  if (!confirm('移除勾選的 '+indices.length+' 顆音並產生新版？可復原這次編修。尚未複製的提示詞會關閉。')) return;
  stopReview();
  elements.reviewApply.disabled = true;
  try {
    await fetchJson(session.url+'/edit', reviewPost({...session.data, indices, action:'review_remove'}));
    if (session.url === jobUrl) {
      if (session === reviewSession) closePrompt();
      signature = null;
      void refresh();
    }
  } catch (err) {
    if (session === reviewSession) elements.reviewStatus.textContent = err.message;
  } finally { elements.reviewApply.disabled = false; }
};
function updatePromptStatus() {
  elements.localReview.hidden = activeJob?.workflow !== 'piano_solo' || !!activeJob.preview_range;

  const count = promptSections.length;
  promptReview.hidden = !count;
  promptSummary.textContent = count ? '已帶入 ' + count + ' 段' : '尚未選取段落';
  promptCount.textContent = count ? 'AI 已加入 ' + count + ' 段，可繼續拖曳' : 'AI 框選中 · 請在波形或鋼琴卷軸拖曳';
  promptOpen.textContent = promptPanel.hidden ? 'AI 調整提示詞' : count ? '查看 AI 提示詞（' + count + '）' : 'AI 框選中';
  loopRange.disabled = !promptPanel.hidden && count !== 1;
  elements.loopLabel.textContent = promptPanel.hidden ? '循環試聽'
    : count === 1 ? '循環試聽 AI 選取段落' : '循環試聽（限單一段落）';
  promptDone.disabled = !count;
  promptCopy.disabled = !count || !!promptVoice;
  promptMore.disabled = !!promptVoice;
  promptHint.textContent = promptPanel.hidden ? '先框選再按 AI，或先按 AI 再框選，都會自動帶入時間。'
    : 'AI 框選中 · 拖曳會新增段落。退出 AI 後可回到一般編修。';
}

function showPromptRanges() {
  clearReview();
  updatePromptStatus();
  promptRanges.replaceChildren(...promptSections.map((region, index) => {
    const row = document.createElement('div');
    row.className = 'prompt-range';
    const heading = document.createElement('div');
    heading.className = 'edit-row';
    const label = document.createElement('strong');
    label.textContent = (index + 1) + ' · ' + region.bounds.map(longTimestamp).join('–');
    const remove = document.createElement('button');
    remove.type = 'button';
    remove.textContent = '移除';
    remove.setAttribute('aria-label', '移除第 ' + (index + 1) + ' 段');
    remove.addEventListener('click', () => {
      if (promptVoice && promptVoice.region !== region) {
        showPromptNotice('請先完成正在進行的語音輸入。');
        return;
      }
      cancelPromptVoice(region);
      promptSections.splice(index, 1);
      showPromptNotice('');
      if (!promptSections.length) promptCapture.hidden = false;
      showPromptRanges();
      (promptRanges.querySelectorAll('.prompt-range > .edit-row button')[index] || promptStart).focus();
    });
    heading.append(label, remove);
    const options = document.createElement('div');
    options.className = 'prompt-symptoms';
    options.setAttribute('role', 'group');
    options.setAttribute('aria-label', '第 ' + (index + 1) + ' 段的問題');
    for (const [key, [name]] of promptSymptoms.entries()) {
      const choice = document.createElement('label'), check = document.createElement('input');
      check.type = 'checkbox';
      check.checked = region.symptoms.has(key);
      check.addEventListener('change', () => {
        if (check.checked) region.symptoms.add(key);
        else region.symptoms.delete(key);
        updatePromptText();
      });
      choice.append(check, ' ' + name);
      options.append(choice);
    }
    const customLabel = document.createElement('label'), customCheck = document.createElement('input');
    const customField = document.createElement('div'), customInput = document.createElement('textarea');
    const customInputLabel = document.createElement('label'), voiceRow = document.createElement('div');
    const voiceButton = document.createElement('button'), voiceNotice = document.createElement('span');
    customLabel.append(customCheck, ' 自訂問題');
    customCheck.type = 'checkbox';
    customCheck.checked = region.custom;
    customCheck.setAttribute('aria-controls', 'promptCustom' + index);
    customField.className = 'prompt-custom';
    customField.hidden = !region.custom;
    customField.id = 'promptCustom' + index;
    customInput.id = customField.id + '-text';
    customInputLabel.htmlFor = customInput.id;
    customInputLabel.textContent = '自訂問題說明';
    voiceRow.className = 'edit-row';
    voiceButton.type = 'button';
    voiceButton.textContent = '語音輸入';
    voiceButton.title = '允許麥克風後即可口述，錄音在本機轉成文字。';
    voiceNotice.className = 'quiet';
    voiceNotice.setAttribute('role', 'status');
    voiceRow.append(voiceButton, voiceNotice);
    customField.append(customInputLabel, customInput, voiceRow);
    bindPromptVoice(region, customInput, voiceButton, voiceNotice);
    customInput.rows = 2;
    customInput.maxLength = 1000;
    customInput.placeholder = '這一段的問題，以及原音應該怎麼彈';
    customInput.value = region.customText;
    customCheck.addEventListener('change', () => {
      region.custom = customCheck.checked;
      customField.hidden = !region.custom;
      if (region.custom) customInput.focus();
      else cancelPromptVoice(region);
      updatePromptText();
    });
    customInput.addEventListener('input', () => {
      region.customText = customInput.value;
      updatePromptText();
    });
    options.append(customLabel, customField);
    row.append(heading, options);
    return row;
  }));
  updatePromptText();
  updatePosition();
}
function showPromptNotice(message) {
  promptNotice.textContent = message;
  promptNotice.hidden = !message;
  if (!promptCapture.hidden && message) promptCount.textContent = message;
}
function addPromptRange(a, b) {
  if (promptVoice) {
    showPromptNotice('請先完成正在進行的語音輸入。');
    return false;
  }
  const start = Math.round(a * 1000), end = Math.min(Math.round(b * 1000), Math.round(duration * 1000));
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= end ||
      b > duration + .0005) {
    showPromptNotice('請輸入歌曲範圍內的有效起點與終點，例如 0:10.500–0:14。');
    return false;
  }
  if (promptSections.some(({bounds}) => bounds[0] === start / 1000 && bounds[1] === end / 1000)) {
    showPromptNotice('這段已經加入。');
    return false;
  }
  showPromptNotice('');
  promptSections.push({bounds:[start / 1000, end / 1000], symptoms:new Set(), custom:false, customText:''});
  promptSections.sort((left, right) => left.bounds[0] - right.bounds[0] || left.bounds[1] - right.bounds[1]);
  showPromptRanges();
  return true;
}
function closePrompt(restoreFocus = false) {
  if (promptPanel.hidden) return;
  cancelPromptVoice();
  clearReview();
  promptPanel.hidden = true;
  promptOpen.setAttribute('aria-expanded', 'false');
  showPromptNotice('');
  promptCopyNotice.textContent = promptStart.value = promptEnd.value = promptText.value = promptNotes.value = '';
  promptSections.length = 0;
  promptCapture.hidden = true;
  promptRanges.replaceChildren();
  updatePromptStatus();
  toggleSelection(selecting);
  updateRepairControls();
  updatePosition();
  if (restoreFocus) (repairBar.hidden ? promptOpen : promptFromRange).focus();
}
function openPrompt() {
  if (activeJob?.state !== 'done' || !duration || !tracks.length) return;
  if (promptPanel.hidden) {
    promptPanel.hidden = false;
    promptOpen.setAttribute('aria-expanded', 'true');
    toggleSelection(selecting);
    updateRepairControls();
    // Import exactly once. Subsequent AI drags never replace the edit selection.
    if (selection) addPromptRange(...selection);
  }
  if (promptSections.length) return reviewPrompt();
  updatePromptStatus();
  if (!promptNotice.hidden) promptCount.textContent = promptNotice.textContent;
  capturePrompt();
}
function capturePrompt() {
  promptCapture.hidden = false;
  promptTypeTime.focus({preventScroll:true});
  wave.scrollIntoView({block:'center'});
}
elements.localOpen.onclick = () => {
  openPrompt();
  promptCapture.hidden = true;
  if (promptSections.length) {
    elements.reviewScan.focus();
    elements.reviewScan.scrollIntoView({block:'center'});
  } else {
    promptStart.focus();
    promptBounds.scrollIntoView({block:'center'});
    showPromptNotice('輸入起訖時間，或在波形拖曳選取，再按「本機校對多餘音」。');
  }
};
promptOpen.addEventListener('click', openPrompt);
promptFromRange.addEventListener('click', openPrompt);
promptTypeTime.addEventListener('click', () => {
  promptStart.focus({preventScroll:true});
  promptBounds.scrollIntoView({block:'center'});
});
function reviewPrompt() {
  if (promptVoice) {
    promptVoice.button.focus();
    return;
  }
  showPromptNotice('');
  promptCapture.hidden = true;
  promptText.scrollTop = 0;
  promptTitle.focus({preventScroll:true});
  promptPanel.scrollIntoView({block:'start', behavior:matchMedia('(prefers-reduced-motion: reduce)').matches ? 'instant' : 'smooth'});
}
promptDone.addEventListener('click', reviewPrompt);
promptMore.addEventListener('click', capturePrompt);
promptClose.addEventListener('click', () => closePrompt(true));
promptCancel.addEventListener('click', () => closePrompt(true));
promptBounds.addEventListener('submit', event => {
  event.preventDefault();
  if (addPromptRange(readTimestamp(promptStart.value), readTimestamp(promptEnd.value))) {
    promptStart.value = promptEnd.value = '';
    reviewPrompt();
  }
});
promptNotes.addEventListener('input', updatePromptText);
promptCopy.addEventListener('click', async () => {
  if (promptStart.value.trim() || promptEnd.value.trim()) {
    showPromptNotice('還有時間尚未加入。請按「加入時間範圍」或清空起點與終點，再複製。');
    (promptStart.value ? promptEnd : promptStart).focus();
    return;
  }
  showPromptNotice('');
  updatePromptText();
  const text = promptText.value;
  if (!text) return;
  try {
    await navigator.clipboard.writeText(text);
    if (text !== promptText.value) return;
    promptCopyNotice.textContent = '已複製，可貼到 AI 聊天室。';
  } catch {
    if (text !== promptText.value) return;
    promptText.focus();
    promptText.select();
    promptCopyNotice.textContent = '已選取提示詞，請用瀏覽器的複製功能。';
  }
});
function updateRepairControls() {
  const span = selection ? selection[1] - selection[0] : 0;
  const canRepair = activeJob?.state === 'done' && !activeJob.preview_range && activeJob.repair_available;
  const canCrop = canCropResult();
  const keep = canCrop ? cropRange(false) : null;
  const cut = canCrop ? cropRange(true) : null;
  const canPrompt = activeJob?.state === 'done' && !!tracks.length;
  promptFromRange.hidden = !canPrompt;
  repairBar.hidden = !promptPanel.hidden || !(canRepair || canCrop || canPrompt) || !selection || !!singleNote || !!gesture;
  removeSelectedEdge.hidden = !cut;
  keepSelected.hidden = !keep;
  removeSelectedEdge.disabled = keepSelected.disabled = cropPending || !!activeJob?.edit_state;
  undoOutside.hidden = !repairBar.hidden || !activeJob?.can_undo;
  if (!repairBar.hidden) {
    repairRange.textContent = selection.map(value => value.toFixed(2)).join('–') + ' 秒' +
      (span > 90 ? '（重算最多 90 秒）' : '');
  }
  for (const button of editButtons) {
    const action = button.dataset.edit;
    const solo = activeJob?.workflow === 'piano_solo';
    button.disabled = !!activeJob?.edit_state || (action === 'undo' && !activeJob?.can_undo) ||
      (repairActions.has(action) && (!canRepair || span < 0.00999 || span > 90));
    if (action === roomCleanup) {
      button.hidden = !solo || !canRepair;
      button.disabled ||= !button.hasAttribute('data-whole-song') && span < 0.00999;
    }
    if (button.hasAttribute('data-legacy')) button.hidden = activeJob?.workflow !== 'yourmt3';
    if (button.hasAttribute('data-vocal-repair')) button.hidden = solo;
    if (button.hasAttribute('data-vocal-repair')) button.hidden ||= !canRepair;
    if (action === 'undo' && button.closest('#repairBar')) button.hidden = !canRepair;
    if (action === 'rebuild_piano') button.hidden = !solo || !canRepair;
  }
}
clearRange.addEventListener('click', () => {
  selection = singleNote = null;
  rangeStart.value = rangeEnd.value = '';
  selectionInfo.textContent = '在波形或鋼琴卷軸拖曳一段，即可選擇重算方式。';
  updateRepairControls();
  updatePosition();
});
selectRange.addEventListener('click', () => toggleSelection(!selecting));
advancedEdit.addEventListener('toggle', drawRoll);
for (const canvas of [wave, roll]) {
  const keyboard = canvas === roll ? 43 : 0;
  function point(event, span) {
    const rect = canvas.getBoundingClientRect();
    const x = event.clientX - rect.left - keyboard;
    return span.start + Math.max(0, Math.min(1, x / (rect.width - keyboard))) * span.size;
  }
  canvas.addEventListener('pointerdown', event => {
    if (event.button !== 0 || seek.disabled) return;
    const span = canvas === roll ? windowRange() : {start:0, size:duration};
    if (gesture || !event.isPrimary) return;
    if (promptPanel.hidden && !selecting && !activeJob?.repair_available && !canCropResult() &&
        !(activeJob?.state === 'done' && tracks.length) && !(canvas === roll && advancedEdit.open)) {
      seekTo(point(event, span));
      return;
    }
    canvas.setPointerCapture(event.pointerId);
    gesture = {origin:point(event, span), span, clientX:event.clientX, canvas, pointerId:event.pointerId, dragging:false};
  });
  function draggedRange(event) {
    return [gesture.origin, point(event, gesture.span)].sort((a, b) => a - b);
  }
  canvas.addEventListener('pointermove', event => {
    if (gesture?.canvas === canvas && gesture.pointerId === event.pointerId && Math.abs(event.clientX - gesture.clientX) > 3) {
      if (!gesture.dragging) {
        audio.pause();
        gesture.dragging = true;
        updateRepairControls();
      }
      gesture.range = draggedRange(event);
      updatePosition();
    }
  });
  canvas.addEventListener('pointerup', event => {
    if (gesture?.canvas !== canvas || gesture.pointerId !== event.pointerId) return;
    if (gesture.dragging || Math.abs(event.clientX - gesture.clientX) > 3) {
      audio.pause();
      if (!promptPanel.hidden) {
        if (!promptVoice) promptCapture.hidden = false;
        addPromptRange(...draggedRange(event));
      } else setSelection(gesture.origin, point(event, gesture.span));
    } else if (promptPanel.hidden && canvas === roll && (selecting || advancedEdit.open)) {
      const rect = canvas.getBoundingClientRect(), x = event.clientX - rect.left, y = event.clientY - rect.top;
      const picked = hitNotes.findLast(n => x >= n.x && x <= n.x + n.width && y >= n.y - 1 && y <= n.y + n.height + 1);
      if (picked) setSelection(picked.note[0], picked.note[1], picked);
      else seekTo(gesture.origin);
    } else {
      seekTo(gesture.origin);
    }
    gesture = null;
    updateRepairControls();
    updatePosition();
  });
  canvas.addEventListener('pointercancel', event => {
    if (gesture?.pointerId !== event.pointerId) return;
    gesture = null;
    updateRepairControls();
    updatePosition();
  });
}
editScope.addEventListener('change', () => {
  singleNote = null;
  if (selection) selectionInfo.textContent = '套用至起點落在所選段落內的音符。';
  drawRoll();
  updateRepairControls();
});
new ResizeObserver(updatePosition).observe(roll);

function buildTracks() {
  trackList.replaceChildren();
  trackEmpty.hidden = !!tracks.length;
  if (!tracks.length) {
    trackEmpty.textContent = '這段音訊沒有辨識到音符。';
    return;
  }
  const total = tracks.reduce((sum, track) => sum + track.notes.length, 0);
  const rows = [{name:'全部音軌',color:canvasColors.time,count:total},
                ...tracks.map(track => ({...track,count:track.notes.length}))];
  rows.forEach((track, i) => {
    const button = document.createElement('button');
    button.type = 'button';
    button.setAttribute('aria-pressed', String(i === selected + 1));
    const swatch = document.createElement('span');
    swatch.className = 'swatch';
    swatch.style.background = track.color;
    const label = document.createElement('span');
    label.className = 'track-label';
    label.textContent = names[track.name] || track.name;
    label.title = track.name;
    const count = document.createElement('small');
    count.textContent = track.count;
    count.setAttribute('aria-label', track.count + ' 個音符');
    button.append(swatch, label, count);
    button.addEventListener('click', () => {
      selected = i - 1;
      editScope.value = i === 0 ? '-1' : tracks[selected].program;
      editScope.dispatchEvent(new Event('change'));
      [...trackList.children].forEach(child => child.setAttribute('aria-pressed', String(child === button)));
      drawRoll();
    });
    trackList.append(button);
  });
}
function clearResult() {
  closePrompt();
  clearGlow();
  elements.glowOpen.hidden = true;
  currentProgress = null;
  updateProgressDetail();
  stopLive();
  liveChunks = [];
  liveResume = false;
  liveBuffers.clear();
  updateLiveNotice();
  if (longSource?.mode === 'style') closePreviewSelection();
  for (const element of [audio, midiAudio]) {
    element.pause();
    element.removeAttribute('src');
    element.load();
  }
  pendingTime = auditionRange = null;
  followPlayback();
  duration = 0;
  peaks = [];
  tracks = [];
  selected = -1;
  mode = '';
  failedYamahaSource = '';
  pianoToneControl.hidden = pianoToneNotice.hidden = true;
  signature = activeJob = null;
  revision = -1;
  selection = singleNote = gesture = null;
  rangeStart.value = rangeEnd.value = '';
  advancedEdit.open = false;
  for (const canvas of [wave, roll]) canvas.classList.remove('repair-ready');
  shiftMs.value = shiftPitch.value = '0';
  stretch.value = '100';
  addPitch.value = '60';
  selectionInfo.textContent = '在波形或鋼琴卷軸拖曳一段，即可選擇重算方式。';
  loopRange.checked = beforeEdit.checked = false;
  beforeLabel.hidden = compareHint.hidden = true;
  sectionEdit.hidden = arrangeCover.hidden = styleComparison.hidden = previewNotice.hidden = midiBinding.hidden = true;
  completedActions.hidden = true;
  analysisStyle.replaceChildren();
  toggleSelection(false);
  status.hidden = false;
  error.hidden = fileNotice.hidden = separationNotice.hidden = rhythmNotice.hidden = pianoDecayNotice.hidden = true;
  progress.hidden = false;
  progress.value = 0;
  stage.textContent = '讀取歌曲狀態';
  percent.textContent = '';
  seek.disabled = play.disabled = zoom.disabled = true;
  seek.max = 1;
  end.textContent = '0:00';
  updateRepairControls();
  balance.disabled = previewMode.disabled = true;
  balance.closest('.mix-control').hidden = false;
  previewMode.closest('label').hidden = true;
  balance.value = '0';
  previewMode.value = 'piano';
  updateMixer();
  trackList.replaceChildren();
  trackEmpty.hidden = false;
  trackEmpty.textContent = '轉譜後顯示樂器與音符數。';
  empty.hidden = false;
  empty.textContent = '等待辨識音符';
  exports.hidden = true;
  elements.localOpen.hidden = true;
  promptOpen.hidden = true;
  updatePosition();
}


async function fetchJson(path, options) {
  const response = await fetch(path, {cache:'no-store', ...options});
  if (response.status === 413) throw new Error('音訊檔超過本機服務的上傳大小限制。');
  const result = await response.json().catch(() => { throw new Error('本機服務無法處理這個要求。'); });
  if (!response.ok) throw new Error(result.error || '本機服務無法處理這個要求。');
  return result;
}

function updateComparison() {
  const available = activeJob?.analysis_variants;
  const sample = activeJob?.preview_range;
  styleComparison.hidden = !available || (activeJob.workflow === 'midi_import' && !activeJob.bound_audio_name) ||
    (activeJob.state !== 'done' && !(activeJob.state === 'error' && (sample || activeJob.original)));
  if (styleComparison.hidden) return;
  const target = analysisStyle.value;
  const show = supportedStyles.filter(style => sample || style !== activeJob.workflow);
  analysisStyle.replaceChildren(...show.map(style => new Option(styles[style].name, style)));
  if (show.includes(target)) analysisStyle.value = target;
  else if (sample) analysisStyle.value = activeJob.workflow;
  const next = analysisStyle.value;
  const state = available[next]?.state;
  const full = activeJob.is_segment ? '完整段落' : '整首';
  compareStyle.textContent = state === 'done' ? '開啟' + full + '版'
    : ['queued', 'running'].includes(state) ? '查看完整轉錄進度' : '轉錄' + full + '以匯出';
  auditionStyle.hidden = !previewSupported;
  auditionStyle.textContent = previewBatch ? '選段試聽' : sample && next === activeJob.workflow
    ? activeJob.state === 'error' ? '重試這段' : '重聽這段' : '先分析 30 秒';
  styleHelp.textContent = (styles[next] ?? styles.tsumugi_v2).hint + (previewSelectionSupported && (previewBatch || next !== activeJob.workflow)
    ? ' 可先從原音框選最多 30 秒再分析。'
    : sample ? ' 換風格會分析同一段。' : previewSupported ? ' 短版從目前播放位置開始。' : '');
}
analysisStyle.addEventListener('change', updateComparison);

async function selectStyle(button, target = '', preview = false) {
  if (styleRequestPending || !activeJob) return;
  const id = activeId;
  const sample = activeJob.preview_range;
  if (preview && sample && target === activeJob.workflow && activeJob.state === 'done') {
    seekTo(0);
    playAudio();
    return;
  }
  const position = currentPosition() + (sample?.[0] ?? 0);
  const params = new URLSearchParams();
  if (target) params.set('workflow', target);
  if (preview) {
    params.set('preview_start', (sample?.[0] ?? position).toFixed(3));
    if (previewSelectionSupported && sample) params.set('preview_end', sample[1].toFixed(3));
  }
  styleRequestPending = true;
  button.disabled = compareStyle.disabled = auditionStyle.disabled = true;
  error.hidden = true;
  try {
    const variant = activeJob?.analysis_variants?.[target];
    const result = !preview && variant?.state === 'done' ? variant
      : await fetchJson(jobUrl + '/arrange?' + params, {method:'POST', headers:localPost});
    if (id === activeId) {
      selectSong(result.id, preview ? 0 : position);
    }
  } catch (err) {
    if (id === activeId) showError(err.message);
  } finally {
    styleRequestPending = false;
    button.disabled = compareStyle.disabled = auditionStyle.disabled = false;
  }
}

function updateCompletedActions() {
  const job = activeJob;
  completedActions.hidden = !completedActionsSupported || !job?.original || job.state !== 'done' ||
    !['piano_solo', 'tsumugi_v2', 'groove_beta', 'anime_steady'].includes(job.workflow);
  cropResult.hidden = !canCropResult();
  cropResult.disabled = !!job?.edit_state;
}

function canCropResult() {
  return completedActionsSupported && activeJob?.state === 'done' && activeJob.original &&
    !activeJob.preview_range && activeJob.workflow !== 'midi_import' && !!activeJob.tracks?.length;
}

function cropRange(remove) {
  if (!selection || singleNote) return null;
  const limit = Math.min(duration, activeJob.crop_duration || duration);
  const start = Math.max(0, selection[0]), end = Math.min(limit, selection[1]);
  if (end - start < .01 - 1e-9) return null;
  const edgeTolerance = Math.min(1.25, Math.max(.15, limit * 4 / Math.max(1, wave.clientWidth)));
  const head = start <= edgeTolerance, tail = end >= limit - edgeTolerance;
  if (!remove) return head && tail ? null : {start, end};
  if (head && !tail) return {start:end, end:limit};
  if (tail && !head) return {start:0, end:start};
  return null;
}

async function cropCurrentSelection(remove) {
  if (!canCropResult() || cropPending || activeJob.edit_state) return;
  const span = cropRange(remove);
  if (!span) return;
  const id = activeId;
  cropPending = true;
  updateRepairControls();
  error.hidden = true;
  try {
    const result = await fetchJson(jobUrl + '/crop', {
      method:'POST', headers:{...localPost, 'Content-Type':'application/json'},
      body:JSON.stringify({...span, revision}),
    });
    if (activeId === id) selectSong(result.id, 0);
  } catch (err) {
    if (activeId === id) showError(err.message);
  } finally {
    cropPending = false;
    updateRepairControls();
  }
}

removeSelectedEdge.addEventListener('click', () => cropCurrentSelection(true));
keepSelected.addEventListener('click', () => cropCurrentSelection(false));
cropResult.addEventListener('click', () => {
  toggleSelection(true);
  if (cropRange(false)) {
    updateRepairControls();
    return;
  }
  wave.scrollIntoView({block:'center'});
  selectRange.focus({preventScroll:true});
  fileNotice.hidden = false;
  fileNotice.textContent = '在主波形或鋼琴卷軸框選頭尾，再按「切除選取段」。';
});
regenerateResult.addEventListener('click', async () => {
  const id = activeId;
  const position = currentPosition();
  regenerateResult.disabled = true;
  error.hidden = true;
  try {
    const result = await fetchJson(jobUrl + '/regenerate', {method:'POST', headers:localPost});
    if (id === activeId) selectSong(result.id, position);
  } catch (err) {
    if (id === activeId) showError(err.message);
  } finally {
    regenerateResult.disabled = false;
  }
});
arrangeCover.addEventListener('click', () => selectStyle(arrangeCover));
compareStyle.addEventListener('click', () => selectStyle(compareStyle, analysisStyle.value));
auditionStyle.addEventListener('click', () => {
  if (previewSelectionSupported && activeJob?.original && (previewBatch || analysisStyle.value !== activeJob.workflow)) {
    openStylePreview();
  } else {
    void selectStyle(auditionStyle, analysisStyle.value, true);
  }
});
bindAudio.addEventListener('click', () => bindingFile.click());
async function manageSong(row, removing) {
  const id = row.dataset.id;
  const selection = row.querySelector('.song');
  const actions = row.querySelectorAll('.song-actions button');
  const neighbour = row.nextElementSibling || row.previousElementSibling;
  const focused = row.contains(document.activeElement);
  queueNotice.hidden = true;
  for (const button of actions) button.disabled = true;
  try {
    await fetchJson('/jobs/' + id + (removing ? '' : '/cancel'),
      {method:removing ? 'DELETE' : 'POST', headers:localPost});
    if (removing) {
      if (activeId === id) selectSong(neighbour?.dataset.id || '');
      row.remove();
      cacheCheckedAt = 0;
      if (focused) (neighbour?.querySelector('.song') || drop).focus();
    } else {
      row.querySelector('.song-cancel').hidden = true;
      if (focused) selection.focus();
    }
    void refresh();
  } catch (err) {
    queueNotice.textContent = err.message;
    queueNotice.hidden = false;
  } finally {
    for (const button of actions) button.disabled = false;
  }
}
bindingFile.addEventListener('change', async () => {
  const selected = bindingFile.files[0];
  bindingFile.value = '';
  if (!selected || activeJob?.workflow !== 'midi_import') return;
  const id = activeId, form = new FormData();
  form.append('audio', selected);
  bindAudio.disabled = true;
  error.hidden = true;
  try {
    const result = await fetchJson(jobUrl + '/bind-audio', {method:'POST', headers:localPost, body:form});
    if (activeId === id) selectSong(result.id, currentPosition());
  } catch (err) {
    if (activeId === id) showError(err.message);
  } finally {
    bindAudio.disabled = false;
  }
});

function selectSong(id, at = null) {
  if (id === activeId) return;
  if (activeId && duration) {
    const position = currentPosition();
    positions.set(activeId, position);
    const group = activeJob?.analysis_group;
    const sibling = group && [...songList.children].find(row => row.dataset.id === id && row.dataset.group === group);
    if (at === null && sibling) {
      at = position + (activeJob.preview_range?.[0] ?? 0) - Number(sibling.dataset.previewStart || 0);
    }
  }
  if (at !== null) positions.set(id, Math.max(0, at));
  clearResult();
  editScope.replaceChildren();
  activeId = id;
  jobUrl = id ? '/jobs/' + id : '';
  fileName.textContent = id ? '讀取歌曲' : '尚未載入音訊';
  if (!id) status.hidden = true;
  for (const row of songList.children) {
    const button = row.querySelector('.song');
    const isActive = row.dataset.id === id;
    button.setAttribute('aria-current', String(isActive));
    if (isActive) fileName.textContent = fileName.title = button.firstElementChild.textContent;
  }
  if (!refreshing) void refresh();
}

function showJob(job) {
  activeJob = job;
  updateGlowButton();
  const solo = job.workflow === 'piano_solo';
  const groove = job.workflow === 'groove_beta';
  const steady = job.workflow === 'anime_steady';
  const cover = job.workflow === 'tsumugi_v2' || groove || steady;
  const imported = job.workflow === 'midi_import';
  const sample = job.preview_range;
  updateComparison();
  updateCompletedActions();
  arrangeCover.hidden = !!job.analysis_variants || !solo || job.state !== 'done' || job.arrangement_state === undefined;
  arrangeCover.textContent = job.arrangement_state === 'error' ? '重試動畫歌改編'
    : job.arrangement_state ? '查看動畫歌版' : '用動畫歌模式重算';
  fileName.textContent = fileName.title = job.filename;
  midiBinding.hidden = !imported || job.state !== 'done';
  if (imported) {
    bindAudio.textContent = job.bound_audio_name ? '更換綁定原音' : '綁定原音';
    boundAudio.textContent = job.bound_audio_name ? '已綁定 ' + job.bound_audio_name : '可單獨播放 MIDI，綁定後可混聽或重新分析。';
  }
  previewNotice.hidden = !sample;
  if (sample) previewNotice.textContent = '試聽片段 ' + longTimestamp(sample[0]) + '–' + longTimestamp(sample[1]) +
    ('。拖曳原音／MIDI 滑桿比較。' + (previewBatch ? '可下載這段 MIDI，或再轉錄完整版本。' : '滿意後再完整轉錄以匯出。'));
  stage.textContent = job.stage + (job.state === 'running' && job.processed && job.duration ?
    ' · ' + time(job.processed) + ' / ' + time(job.duration) : '');
  if (job.state === 'running' && !job.step_total && job.started_at) progress.removeAttribute('value');
  else progress.value = job.percent;
  progress.hidden = ['error', 'cancelled'].includes(job.state);
  percent.textContent = job.state === 'running' && job.started_at
    ? '整體約 ' + Math.floor(job.percent) + '%' : progress.hidden ? '' : Math.floor(job.percent) + '%';
  const melodyOnly = cover && job.state === 'done' &&
    job.tracks.some(track => track.program === 100 && track.notes.length) &&
    !job.tracks.some(track => track.program === 0 && track.notes.length);
  let notice = job.separationNotice || (melodyOnly ? '這次改編只有右手主旋律，左手伴奏為空。可用同一段原音比較其他分析方式。' : '');
  if (!notice && groove && job.state === 'done' && job.groove_gap_notes > 0) {
    notice = '已比對原曲伴奏，左手空段補入 ' + job.groove_gap_notes + ' 顆音。';
  }
  if (groove && job.state === 'done' && job.groove_vocal_tails > 0) {
    notice = [notice, '已比對原唱，銜接 ' + job.groove_vocal_tails + ' 顆右手音的音尾。'].filter(Boolean).join(' ');
  }
  if (job.velocity_fallback) {
    notice = [notice, '音符力度估算超過 ' + job.velocity_fallback + ' 秒，已沿用初步辨識的力度繼續轉錄。']
      .filter(Boolean).join(' ');
  } else if (job.state === 'running' && job.stage.endsWith('估算音符力度') && job.velocity_limit) {
    notice = '力度估算最多等候 ' + job.velocity_limit + ' 秒，逾時會以已辨識的音符繼續。';
  }
  separationNotice.hidden = !notice;
  separationNotice.textContent = notice;
  pianoDecayNotice.hidden = !solo || job.state !== 'done';
  if (!pianoDecayNotice.hidden) {
    pianoDecayNotice.textContent = Number.isInteger(job.piano_decay_joins)
      ? '初次辨識延音校對完成 · 接回 ' + job.piano_decay_joins + ' 次同鍵重擊' +
        (job.piano_fragments ? ' · 清除 ' + job.piano_fragments + ' 顆疑似碎音' : '')
      : job.piano_model === 'Basic Pitch'
        ? '這首使用 Basic Pitch · 延音校對適用於 ByteDance Piano'
        : '舊轉譜結果 · 用新版重新辨識可取得延音校對紀錄';
  }
  rhythmNotice.hidden = !Number.isFinite(job.bpm);
  if (!rhythmNotice.hidden) {
    const source = {accompaniment:'伴奏估測', percussion_bass:'鼓與低音估測',
      mixture:'混音估測', default:'節拍不明，使用預設值'}[job.rhythmSource];
    const setting = {off:'關閉', sixteenth:'柔和 1/16', triplet:'柔和三連音'}[job.alignment];
    rhythmNotice.textContent = job.bpm + ' BPM（' + source + '） · 拍點對齊 ' +
      (job.rhythmSource === 'default' && job.alignment !== 'off' ? '未套用' : setting);
  }
  if (job.state === 'error') showError(job.error);
  const midiOnly = isMidiOnly(job);
  if (job.original && !duration && (!midiOnly || job.state === 'done')) {
    duration = sample ? Math.min(job.duration, sample[1] - sample[0]) : job.duration;
    peaks = sample ? job.waveform.slice(0, Math.ceil(job.waveform.length * duration / job.duration)) : job.waveform;
    seek.max = duration;
    end.textContent = time(duration);
    if (job.durationMismatch) {
      fileNotice.textContent = '此 MP3 的檔案大小與時長標記不符。可讀取的音訊長度為 ' + time(duration) + '。';
      fileNotice.hidden = false;
    }
    seek.disabled = play.disabled = false;
    pendingTime = positions.get(activeId) ?? 0;
    audio.src = midiOnly ? jobUrl + '/piano.' + previewExtension + '?v=' + job.revision : jobUrl + '/original.' + previewExtension;
  }
  if (job.state === 'running' && job.live_chunks?.length > liveChunks.length) {
    liveChunks = job.live_chunks;
    tracks = job.live_notes.length
      ? [{program:0, name:'Piano', notes:job.live_notes, color:colors[0]}] : [];
    buildTracks();
    empty.hidden = !!tracks.length;
    zoom.disabled = false;
    if (balance.disabled) balance.value = mixSettings.balance;
    balance.disabled = false;
    if (liveResume && currentPosition() < liveChunks.at(-1)) {
      liveResume = false;
      playAudio();
    } else {
      syncLive();
    }
    updateMixer();
    updateLiveNotice();
  }
  const resumeFinal = liveResume && job.state === 'done';
  if (job.state !== 'running' && liveChunks.length) {
    stopLive();
    liveBuffers.clear();
    liveChunks = [];
    liveResume = false;
    updateLiveNotice();
    if (job.state !== 'done') {
      tracks = [];
      selected = -1;
      buildTracks();
      balance.disabled = true;
      updateMixer();
    }
  }
  if (job.state !== 'done') {
    updatePosition();
    return;
  }

  sectionEdit.hidden = cover || imported || !!sample;
  for (const canvas of [wave, roll]) canvas.classList.toggle('repair-ready', !!job.repair_available || !!job.tracks.length);
  editNotice.textContent = job.edit_message || '';
  editNotice.hidden = !job.edit_message;
  editNotice.classList.toggle('error', !!job.edit_error);
  if (job.revision !== revision) {
    const currentProgram = tracks[selected]?.program, scope = editScope.value;
    clearReview();
    revision = job.revision;
    beforeEdit.checked = false;
    tracks = job.tracks.map((track, i) => ({...track, color:colors[i % colors.length]}));
    selected = tracks.findIndex(track => track.program === currentProgram);
    singleNote = null;
    selectionInfo.textContent = selection ? '選取 ' + (selection[1] - selection[0]).toFixed(2) + ' 秒。'
      : '在波形或鋼琴卷軸拖曳一段，即可選擇重算方式。';
    buildTracks();
    editScope.replaceChildren(new Option('全部音軌', -1),
      ...tracks.map(t => new Option(names[t.name] || t.name, t.program)));
    if (solo && !tracks.length) editScope.add(new Option('鋼琴（新增）', 0));
    if (!solo && !cover && !tracks.some(t => t.program === 100)) editScope.add(new Option('人聲（新增）', 100));
    editScope.value = solo && !tracks.length ? '0' :
      [...editScope.options].some(option => option.value === scope) ? scope : '-1';
    const hasVoice = tracks.some(t => t.program === 100 || t.program === 101);
    empty.hidden = !!tracks.length;
    empty.textContent = solo ? '尚無音符。可框選重算或從進階設定新增鋼琴音符。' : '尚無音符。可重辨識人聲或新增音符。';
    zoom.disabled = false;
    for (const option of previewMode.options) {
      option.hidden = ((cover || imported) && option.value !== 'piano') || (solo && option.value === 'tracks');
      option.disabled = option.hidden || !tracks.length || (option.value === 'lead' && !hasVoice);
      if (option.value === 'piano') option.textContent = groove ? 'Groove 鋼琴' : cover ? '鋼琴改編' : '全鋼琴';
    }
    previewMode.closest('label').hidden = [...previewMode.options].filter(option => !option.disabled).length < 2;
    exports.hidden = (!!sample && !previewBatch) || !tracks.length;
    elements.localOpen.hidden = !solo || !!sample || !tracks.length;
    promptOpen.hidden = !tracks.length;
    if (!tracks.length) closePrompt();
    leadLink.hidden = !!sample || cover || imported || !hasVoice;
    tracksLink.hidden = !!sample || cover || solo || imported;
    pianoLink.textContent = sample ? '下載試聽片段 MIDI' : imported ? '下載 MIDI 原檔' : steady ? '下載穩定伴奏 MIDI' : groove ? '下載 Groove MIDI'
      : cover ? '下載鋼琴改編 MIDI' : '下載全鋼琴 MIDI';
    exports.firstElementChild.textContent = sample ? '這份 MIDI 只收錄上方標示的試聽片段。' : imported ? 'MIDI 原檔可重新下載，也可匯出音符 TXT。' : cover
      ? '用「原音—MIDI」在同一播放位置比較。下載的 MIDI 就是這份鋼琴試聽使用的音符與節拍。'
      : solo
      ? '全鋼琴 MIDI 以中央 C 分成左右手音軌。'
      : hasVoice && job.workflow === 'basic_pitch'
      ? '右手為主旋律，左手為無鼓伴奏。人聲主旋律版降低伴奏音量。'
      : hasVoice
      ? '兩種鋼琴版皆省略鼓組。人聲主旋律鋼琴降低伴奏音量。'
      : '目前沒有辨識到人聲音符。可框選缺漏段落重辨識或手動補音。';
    for (const [link, name] of [[pianoLink, 'piano'],[tracksLink, 'tracks'],[leadLink, 'lead']]) {
      link.href = jobUrl + '/' + name + '.mid?v=' + revision + (sample ? '&sample=1' : '');
    }
    const currentMode = [...previewMode.options].find(option => option.value === mode && !option.disabled);
    chooseMode(currentMode?.value || (tracks.length ? 'piano' : ''));
  }
  if (resumeFinal) playAudio();
  updateRepairControls();
  updatePosition();
}

let initialLibraryLayout = true;
elements.jumpImport.addEventListener('click', () => { elements.importDrawer.open = true; });
let refreshing = false, refreshTimer;
async function refresh() {
  if (refreshing) return;
  refreshing = true;
  clearTimeout(refreshTimer);
  try {
    const requestedId = activeId;
    const jobs = await fetchJson('/jobs');
    queueJobs = jobs;
    if (initialLibraryLayout) {
      initialLibraryLayout = false;
      if (jobs.length && matchMedia('(max-width:580px)').matches &&
          !elements.importDrawer.contains(document.activeElement)) elements.importDrawer.open = false;
    }
    queuePanel.hidden = !jobs.length && !cacheSupported;
    queueSummary.textContent = jobs.filter(job => job.state === 'done').length + ' / ' + jobs.length + ' 首完成';
    const rows = new Map([...songList.children].map(row => [row.dataset.id, row]));
    for (const job of jobs) {
      let row = rows.get(job.id);
      rows.delete(job.id);
      if (!row) {
        row = songRowTemplate.content.firstElementChild.cloneNode(true);
        row.dataset.id = job.id;
        const button = row.querySelector('.song');
        const label = button.firstElementChild;
        label.textContent = label.title = job.filename;
        button.addEventListener('click', () => selectSong(job.id));
        for (const [selector, removing] of [['.song-cancel', false], ['.song-remove', true]]) {
          const action = row.querySelector(selector);
          action.setAttribute('aria-label', action.title + '：' + job.filename);
          action.addEventListener('click', () => manageSong(row, removing));
        }
        songList.append(row);
      }
      const button = row.querySelector('.song');
      button.setAttribute('aria-current', String(job.id === activeId));
      row.querySelector('.song-actions').hidden = !jobControlsSupported;
      row.querySelector('.song-cancel').hidden = !jobControlsSupported ||
        !['queued', 'running'].includes(job.state) || !!job.cancel_requested;
      row.dataset.group = job.analysis_group || '';
      row.dataset.previewStart = job.preview_range?.[0] ?? '';
      row.dataset.saved = job.state === 'done';
      const stamp = row.querySelector('.song-stamp');
      stamp.textContent = songStamp(job);
      stamp.hidden = !stamp.textContent;
      stamp.title = stamp.hidden ? '' : new Date(job.completed_at * 1000).toLocaleString();
      const workflow = job.workflow === 'midi_import' ? '匯入 MIDI' : styles[job.workflow]?.name;
      const state = job.edit_state ? job.edit_message : job.stage +
        (job.state === 'running' ? ' ' + Math.floor(job.percent) + '%' : '');
      const result = job.result_kind === 'crop' ? ' · 裁切版' : job.result_kind === 'regenerate' ? ' · 重新生成' : '';
      button.querySelector('small.quiet').textContent = workflow ? workflow + (job.preview_range ? ' 試聽' : '') + result + '｜' + state : state;
      showRowCache(row);
    }
    for (const row of rows.values()) row.remove();
    if (requestedId === activeId && !jobs.some(job => job.id === activeId) && (activeId || jobs.length)) {
      selectSong(jobs[0]?.id || '');
    }
    const current = jobs.find(job => job.id === activeId);
    currentProgress = current;
    updateProgressDetail();
    if (cacheSupported && Date.now() - cacheCheckedAt >= 7000) void refreshCache();
    const next = current && JSON.stringify(current);
    if (current && next !== signature) {
      const id = activeId, path = jobUrl;
      const job = await fetchJson(path);
      if (id === activeId) {
        signature = next;
        showJob(job);
      }
    }
  } catch (err) {
    showError('目前無法讀取本機服務。');
  } finally {
    refreshing = false;
    refreshTimer = setTimeout(refresh, 750);
  }
}
songList.addEventListener('keydown', event => {
  if (!['ArrowDown', 'ArrowUp'].includes(event.key)) return;
  const current = event.target.closest('.song')?.parentElement;
  const row = event.key === 'ArrowDown' ? current?.nextElementSibling : current?.previousElementSibling;
  if (!row) return;
  event.preventDefault();
  row.querySelector('.song').focus();
  selectSong(row.dataset.id);
});

async function sendEdit(action, wholeSong) {
  if (!activeJob || activeJob.state !== 'done' || activeJob.edit_state) return;
  const id = activeId;
  const edit = {action, revision};
  const needsRange = action !== 'undo' && !wholeSong;
  if (needsRange) {
    [edit.start, edit.end] = selection || [];
    if (!repairActions.has(action) && action !== roomCleanup) {
      const program = action === 'add' && activeJob.workflow === 'piano_solo' ? 0 : Number(editScope.value);
      Object.assign(edit, {program, shift_ms:shiftMs.valueAsNumber,
        semitones:shiftPitch.valueAsNumber, stretch:stretch.valueAsNumber, pitch:addPitch.valueAsNumber});
    }
  }
  if (needsRange && (!Number.isFinite(edit.start) || !Number.isFinite(edit.end) || edit.end <= edit.start)) {
    editNotice.textContent = '請先在波形或卷軸框選段落，或輸入起點與終點。';
    editNotice.hidden = false;
    editNotice.classList.add('error');
    return;
  }
  if (singleNote && ['shift', 'delete'].includes(action)) edit.note = singleNote.note;
  editButtons.forEach(button => { button.disabled = true; });
  try {
    await fetchJson(jobUrl + '/edit', {method:'POST',
      headers:{'X-MIDI-Studio':'1','Content-Type':'application/json'}, body:JSON.stringify(edit)});
    if (id === activeId) {
      activeJob.edit_state = 'queued';
      editNotice.textContent = '等待編修';
      editNotice.hidden = false;
      editNotice.classList.remove('error');
      signature = null;
    }
  } catch (err) {
    if (id === activeId) {
      editNotice.textContent = err.message;
      editNotice.hidden = false;
      editNotice.classList.add('error');
      updateRepairControls();
    }
  } finally {
    void refresh();
  }
}
editButtons.forEach(button => button.addEventListener('click', () =>
  sendEdit(button.dataset.edit, button.hasAttribute('data-whole-song'))));

// Pause machine sampling in background tabs, and share samples across open studios.
{
  let timer, pending = false;
  function meter(id, value, description) {
    const el = document.getElementById(id);
    el.style.setProperty('--load', (value ?? 0) + '%');
    el.querySelector('b').textContent = value == null ? '—' : value + '%';
    el.title = description;
  }
  async function pollUsage() {
    clearTimeout(timer);
    if (document.hidden || pending) return;
    pending = true;
    try {
      const response = await fetch('/system-usage', {cache:'no-store', signal:AbortSignal.timeout(5000)});
      if (!response.ok) throw new Error();
      const {cpu, gpu, gpu_name} = await response.json();
      meter('cpuMeter', cpu, '整台電腦 CPU 使用率');
      meter('gpuMeter', gpu, gpu_name ? gpu_name + ' 整體使用率' : '未取得 NVIDIA GPU 使用率');
    } catch {
      meter('cpuMeter', null, '暫時無法取得使用率');
      meter('gpuMeter', null, '暫時無法取得使用率');
    } finally {
      pending = false;
      if (!document.hidden) timer = setTimeout(pollUsage, 3500);
    }
  }
  document.addEventListener('visibilitychange', pollUsage);
  pollUsage();
}

let uploadChain = Promise.resolve();
uploadScope.addEventListener('change', () => setImportMode(false));
function addFiles(files) {
  const batch = [...files];
  const chosenWorkflow = workflow.value;
  const preview = previewSupported && uploadScope.value === 'preview';
  const start = preview ? readTimestamp(uploadStart.value) : null;
  const isMidi = file => midiSupported && /\.midi?$/i.test(file.name);
  if (preview && batch.some(file => !isMidi(file)) && !Number.isFinite(start)) {
    uploadNotice.textContent = '請輸入有效的試聽起點，例如 1:10。';
    uploadNotice.hidden = false;
    uploadStart.focus();
    return;
  }
  const previousId = activeId;
  uploadChain = uploadChain.then(async () => {
    uploadNotice.hidden = false;
    const failed = [];
    for (const [i, audioFile] of batch.entries()) {
      uploadNotice.textContent = '加入佇列 ' + (i + 1) + ' / ' + batch.length + ' · ' + audioFile.name;
      try {
        if (audioFile.size >= 300 * 1024 * 1024) throw new Error('音訊檔須小於 300 MB。');
        const form = new FormData();
        const midi = isMidi(audioFile);
        form.append(midi ? 'midi' : 'audio', audioFile);
        if (!midi) {
          form.append('workflow', chosenWorkflow);
          if (preview) form.append('preview_start', start);
        }
        const result = await fetchJson(midi ? '/midi-jobs' : '/jobs', {method:'POST', headers:localPost, body:form});
        if ((midi || preview) && i === 0 && activeId === previousId) selectSong(result.id, 0);
        void refresh();
      } catch (err) {
        failed.push(audioFile.name + '（' + err.message + '）');
      }
    }
    uploadNotice.hidden = !failed.length;
    uploadNotice.textContent = failed.join('、');
  });
}

const {standardMode, longMode, standardOptions, dropTitle, dropHint, longImport, longFilename,
  longStatus, longAudio, longControls, longTimeline, longHighlight, longHead, longTime, longDuration,
  longStart, longEnd, markLongStart, markLongEnd, playLongClip, clipTitle, longCredit, clipWorkflow,
  longPending, clipTitleLabel, longRangeHelp, closePreviewPicker, previewStyles, previewChoices} = elements;
let longActive = false, longSource = null, longDrag = null, longPlaybackEnd = null;
const longUploadLimit = 1024 * 1024 * 1024;
const localPost = {'X-MIDI-Studio':'1'};
const sourceMode = () => longActive ? 'long' : trimImport.checked ? 'trim'
  : previewSelectionSupported && uploadScope.value === 'preview' ? 'preview' : '';
const isPreviewPicker = () => ['preview', 'style'].includes(longSource?.mode);

function setImportMode(isLong) {
  longActive = isLong;
  standardMode.setAttribute('aria-pressed', String(!isLong));
  longMode.setAttribute('aria-pressed', String(isLong));
  const mode = sourceMode();
  const trimming = mode === 'trim';
  file.multiple = !mode;
  standardOptions.hidden = isLong;
  uploadScopeLabel.hidden = !previewSupported || trimming;
  uploadStartLabel.hidden = isLong || trimming || previewSelectionSupported || uploadScope.value !== 'preview';
  longImport.hidden = !longSource || !['style', mode].includes(longSource.mode);
  if (longImport.hidden) longAudio.pause();
  updateSourcePicker(longImport.hidden ? mode : longSource.mode);
  dropTitle.textContent = isLong ? '拖曳一份串燒或長音檔到這裡'
    : trimming ? '拖曳要裁切的音訊到這裡'
      : mode === 'preview' ? '拖曳一份要試聽的音訊'
      : midiSupported ? '拖曳音訊或 MIDI 到這裡' : '拖曳一首或多首音訊到這裡';
  dropHint.textContent = isLong ? '預聽後標記頭尾，再逐段命名。來源上限 1 GB。'
    : trimming ? '選檔後可框選要轉錄的範圍。'
      : '支援 wav、mp3、flac、m4a 等格式，最長 30 分鐘';
}

function updateSourcePicker(mode) {
  const preview = mode === 'preview' || mode === 'style';
  sourceHeading.textContent = preview ? '從原音選擇試聽範圍'
    : mode === 'trim' ? '選擇要保留的原音' : '長音樂分段';
  longImport.setAttribute('aria-label', sourceHeading.textContent);
  clipCreditLabel.hidden = clipStyleLabel.hidden = mode !== 'long';
  clipTitleLabel.hidden = preview;
  clipTitle.required = !preview;
  queueClip.hidden = preview;
  queueClip.textContent = mode === 'trim' ? '轉錄選取範圍' : '轉錄完整段落';
  previewClip.hidden = !previewSupported;
  previewClip.textContent = preview ? '分析這段' : '先分析 30 秒';
  closePreviewPicker.hidden = !preview;
  previewStyles.hidden = !preview || !previewBatch;
  longRangeHelp.textContent = preview
    ? '拖曳時間軸框選最多 30 秒。可先試聽選取範圍，再按「分析這段」。'
    : '拖曳時間軸框選，或在播放時標記起點、終點。也可直接輸入時間（如 3:42.500）。';
}

function longMessage(message, failed = false) {
  longStatus.textContent = message;
  longStatus.classList.toggle('error', failed);
}

function longTimestamp(seconds) {
  const ms = Math.round(seconds * 1000);
  const whole = Math.floor(ms / 1000);
  const sec = String(whole % 60).padStart(2, '0');
  const fraction = ms % 1000;
  return Math.floor(whole / 60) + ':' + sec + (fraction ? '.' + String(fraction).padStart(3, '0') : '');
}

function readTimestamp(value) {
  const parts = value.trim().split(':');
  if (parts.length > 3 || !/^\d+(?:\.\d{1,3})?$/.test(parts.at(-1))
      || parts.slice(0, -1).some(part => !/^\d+$/.test(part))) return NaN;
  if (parts.length > 1 && (Number(parts.at(-1)) >= 60
      || (parts.length === 3 && Number(parts[1]) >= 60))) return NaN;
  return parts.reduce((total, part) => total * 60 + Number(part), 0);
}

function longLength() {
  return Number.isFinite(longAudio.duration) && longAudio.duration > 0
    ? Math.min(longAudio.duration, longSource?.length ?? Infinity) : 0;
}

function drawLongTimeline() {
  const duration = longLength();
  if (!duration) return;
  const current = Math.min(duration, longAudio.currentTime);
  const toPercent = value => Math.max(0, Math.min(100, 100 * value / duration)) + '%';
  const start = readTimestamp(longStart.value), end = readTimestamp(longEnd.value);
  longTime.textContent = longTimestamp(current);
  longDuration.textContent = longTimestamp(duration);
  longHead.style.left = toPercent(current);
  longHighlight.hidden = !(end > start);
  if (end > start) {
    longHighlight.style.left = toPercent(start);
    longHighlight.style.right = toPercent(duration - end);
  }
}

function setLongRange(start, end) {
  longStart.value = longTimestamp(start);
  longEnd.value = end == null ? '' : longTimestamp(end);
  drawLongTimeline();
}

function getLongRange() {
  const start = readTimestamp(longStart.value);
  // The visible end is rounded to milliseconds. Keep a final cut inside the actual media.
  const typedEnd = readTimestamp(longEnd.value), duration = longLength();
  const end = typedEnd <= duration + 0.001 ? Math.min(duration, typedEnd) : typedEnd;
  const maxSpan = isPreviewPicker() ? 30 : 1800;
  if (!(start >= 0 && end <= duration && end - start >= 0.01 - 1e-9 && end - start <= maxSpan + 1e-9)) {
    longMessage('請標記有效的起點和終點。單段可選 0.01 秒至 ' + (maxSpan === 30 ? '30 秒。' : '30 分鐘。'), true);
    return null;
  }
  return {start, end};
}

function uploadedSource(source) {
  if (!source.upload) {
    const form = new FormData();
    form.append('audio', source.file);
    source.upload = fetchJson('/long-sources', {method:'POST', headers:localPost, body:form})
      .catch(err => {
        source.upload = null;
        throw err;
      });
  }
  return source.upload;
}

function openLongSource(audioFile) {
  const mode = sourceMode();
  if (audioFile.size >= (mode === 'preview' ? 300 * 1024 * 1024 : longUploadLimit)) {
    uploadNotice.hidden = false;
    uploadNotice.textContent = mode === 'preview' ? '音訊檔須小於 300 MB。' : '長音檔須小於 1 GB。';
    return;
  }
  uploadNotice.hidden = true;
  longAudio.pause();
  if (longSource?.url) URL.revokeObjectURL(longSource.url);
  longSource = {file:audioFile, mode, url:URL.createObjectURL(audioFile), requests:Promise.resolve(),
                fallback:false};
  longPlaybackEnd = null;
  longDrag = null;
  longFilename.textContent = audioFile.name;
  longMessage('正在讀取時間軸…');
  longControls.hidden = true;
  queueClip.disabled = previewClip.disabled = false;
  clipTitle.value = mode === 'trim' ? audioFile.name.replace(/\.[^.]+$/, '') : '';
  longCredit.value = '';
  clipWorkflow.value = 'piano_solo';
  longStart.value = '0:00';
  longEnd.value = '';
  updateSourcePicker(mode);
  longImport.hidden = false;
  longAudio.src = longSource.url;
  if (mode === 'preview') {
    setPreviewChoices(workflow.value);
    longImport.scrollIntoView({block:'nearest'});
  }
}

function setPreviewChoices(selected) {
  previewChoices.replaceChildren(...supportedStyles.map(style => {
    const label = document.createElement('label');
    const choice = document.createElement('input');
    choice.type = 'checkbox';
    choice.value = style;
    choice.checked = style === selected;
    label.append(choice, styles[style].name);
    return label;
  }));
}

function openStylePreview() {
  audio.pause();
  longAudio.pause();
  if (longSource?.url) URL.revokeObjectURL(longSource.url);
  const sample = activeJob.preview_range;
  longSource = {mode:'style', target:analysisStyle.value, position:currentPosition(), fallback:true,
    length:sample ? sample[1] - sample[0] : undefined};
  longDrag = longPlaybackEnd = null;
  longFilename.textContent = activeJob.filename;
  setPreviewChoices(longSource.target);
  longMessage('正在讀取原音…');
  longStart.value = longEnd.value = '';
  longControls.hidden = true;
  previewClip.disabled = false;
  queueClip.disabled = false;
  longImport.hidden = false;
  updateSourcePicker('style');
  longAudio.src = jobUrl + '/original.' + previewExtension;
  longImport.scrollIntoView({block:'nearest'});
}

function closePreviewSelection() {
  if (longSource?.url) URL.revokeObjectURL(longSource.url);
  longSource = null;
  longPlaybackEnd = null;
  longAudio.pause();
  longAudio.removeAttribute('src');
  longAudio.load();
  longImport.hidden = true;
}

closePreviewPicker.addEventListener('click', closePreviewSelection);
analysisStyle.addEventListener('change', () => {
  if (longSource?.mode === 'style') closePreviewSelection();
});

longAudio.addEventListener('loadedmetadata', () => {
  if (!longLength()) return;
  if (!longEnd.value) {
    if (isPreviewPicker()) {
      const span = Math.min(30, longLength());
      const start = Math.max(0, Math.min(longSource.position ?? 0, longLength() - span));
      setLongRange(start, Math.min(longLength(), start + span));
      longAudio.currentTime = start;
    } else if (longSource?.mode === 'trim') setLongRange(0, longLength());
  }
  longControls.hidden = false;
  longMessage('');
  drawLongTimeline();
});
longAudio.addEventListener('timeupdate', () => {
  if (longPlaybackEnd !== null && longAudio.currentTime >= longPlaybackEnd) {
    longAudio.pause();
    longAudio.currentTime = longPlaybackEnd;
    longPlaybackEnd = null;
  }
  drawLongTimeline();
});
longAudio.addEventListener('error', async () => {
  const source = longSource;
  if (!source) return;
  if (source.fallback) {
    longMessage('無法試聽這份長音檔。請確認檔案可播放。', true);
    return;
  }
  source.fallback = true;
  longMessage('正在用本機服務準備可播放的音訊…');
  try {
    const {id} = await uploadedSource(source);
    if (source === longSource) longAudio.src = '/long-sources/' + id + '/preview';
  } catch (err) {
    if (source === longSource) longMessage(err.message, true);
  }
});
longAudio.addEventListener('play', () => audio.pause());
audio.addEventListener('play', () => longAudio.pause());

const longTimeAt = event => {
  const box = longTimeline.getBoundingClientRect();
  return longLength() * Math.max(0, Math.min(1, (event.clientX - box.left) / box.width));
};
longTimeline.addEventListener('pointerdown', event => {
  if (!event.isPrimary || event.button !== 0 || !longLength()) return;
  longDrag = {id:event.pointerId, x:event.clientX, time:longTimeAt(event)};
  longTimeline.setPointerCapture(event.pointerId);
});
function markDraggedRange(event) {
  const time = longTimeAt(event);
  const edge = isPreviewPicker() ? Math.max(longDrag.time - 30, Math.min(longDrag.time + 30, time)) : time;
  setLongRange(Math.min(longDrag.time, edge), Math.max(longDrag.time, edge));
}
longTimeline.addEventListener('pointermove', event => {
  if (longDrag?.id === event.pointerId && Math.abs(event.clientX - longDrag.x) > 3) {
    longDrag.moved = true;
    longPlaybackEnd = null;
    longAudio.pause();
    markDraggedRange(event);
  }
});
longTimeline.addEventListener('pointerup', event => {
  if (event.pointerId !== longDrag?.id) return;
  const selected = longDrag.moved || Math.abs(event.clientX - longDrag.x) > 3;
  if (selected) markDraggedRange(event);
  longPlaybackEnd = null;
  longAudio.currentTime = selected ? readTimestamp(longStart.value) : longTimeAt(event);
  longDrag = null;
});
longTimeline.addEventListener('lostpointercapture', () => { longDrag = null; });
for (const [button, field] of [[markLongStart, longStart], [markLongEnd, longEnd]]) {
  button.addEventListener('click', () => {
    field.value = longTimestamp(longAudio.currentTime);
    longPlaybackEnd = null;
    drawLongTimeline();
  });
  field.addEventListener('input', drawLongTimeline);
}
playLongClip.addEventListener('click', () => {
  const range = getLongRange();
  if (!range) return;
  longPlaybackEnd = range.end;
  longAudio.currentTime = range.start;
  longAudio.play().catch(() => longMessage('無法開始播放，請再試一次。', true));
});

function sendClip(source, data, row) {
  if (source.mode === 'trim') {
    source.sending = true;
    if (source === longSource) queueClip.disabled = previewClip.disabled = true;
  }
  row.textContent = '送出中 · ' + data.title;
  const previousId = activeId;
  source.requests = source.requests.then(async () => {
    try {
      const {id} = await uploadedSource(source);
      const result = await fetchJson('/long-sources/' + id + '/segments', {
        method:'POST', headers:{...localPost, 'Content-Type':'application/json'}, body:JSON.stringify(data),
      });
      row.remove();
      longPending.hidden = !longPending.childElementCount;
      if (source === longSource) {
        const sample = data.preview_start !== undefined;
        longMessage((sample ? '已排入短版試聽' : '已排入完整轉錄') + ' · ' + result.filename);
        if ((sample || source.mode === 'trim') && activeId === previousId) selectSong(result.id, 0);
      }
      void refresh();
    } catch (err) {
      row.textContent = data.title + '（' + err.message + '）';
      row.classList.add('error');
      const retry = document.createElement('button');
      retry.type = 'button';
      retry.textContent = '重試送出';
      retry.addEventListener('click', () => {
        row.classList.remove('error');
        sendClip(source, data, row);
      });
      row.append(retry);
      longPending.append(row);
      longPending.hidden = false;
    } finally {
      if (source.mode === 'trim') {
        source.sending = false;
        if (source === longSource) queueClip.disabled = previewClip.disabled = false;
      }
    }
  });
}

async function submitPreview(source, range) {
  const fromJob = source.mode === 'style';
  const selected = previewBatch ? [...previewChoices.querySelectorAll('input:checked')].map(input => input.value)
    : [fromJob ? source.target : workflow.value];
  if (!selected.length) {
    longMessage('請勾選至少一種分析方式。', true);
    return;
  }
  source.sending = previewClip.disabled = true;
  longPlaybackEnd = null;
  longAudio.pause();
  const previousId = activeId;
  const offset = fromJob ? activeJob.preview_range?.[0] ?? 0 : 0;
  const params = new URLSearchParams({
    preview_start:(offset + range.start).toFixed(3), preview_end:(offset + range.end).toFixed(3),
  });
  for (const style of selected) params.append('workflow', style);
  longMessage('正在送出 ' + selected.length + ' 種分析方式…');
  try {
    let result;
    if (fromJob) {
      result = await fetchJson(jobUrl + '/arrange?' + params, {method:'POST', headers:localPost});
    } else {
      const form = new FormData();
      form.append('audio', source.file);
      for (const [key, value] of params) form.append(key, value);
      result = await fetchJson('/jobs', {method:'POST', headers:localPost, body:form});
    }
    if (source === longSource) {
      closePreviewSelection();
      if (activeId === previousId) selectSong(result.id, 0);
    }
    void refresh();
  } catch (err) {
    if (source === longSource) longMessage(err.message, true);
  } finally {
    source.sending = false;
    if (source === longSource) previewClip.disabled = false;
  }
}

longControls.addEventListener('submit', event => {
  event.preventDefault();
  if (longSource?.sending) return;
  const range = getLongRange(), title = clipTitle.value.trim();
  if (!range) return;
  if (isPreviewPicker()) {
    void submitPreview(longSource, range);
    return;
  }
  if (!title) {
    longMessage('請輸入歌名。', true);
    clipTitle.focus();
    return;
  }
  const trimming = longSource.mode === 'trim';
  const data = {...range, title, credit:trimming ? '' : longCredit.value.trim(),
    workflow:trimming ? workflow.value : clipWorkflow.value, segment_id:crypto.randomUUID()};
  if (previewSupported && event.submitter === previewClip) data.preview_start = 0;
  const row = document.createElement('li');
  longPending.append(row);
  longPending.hidden = false;
  longMessage('');
  sendClip(longSource, data, row);
  longAudio.pause();
  longPlaybackEnd = null;
  if (trimming) return;
  longAudio.currentTime = range.end;
  setLongRange(range.end, null);
  clipTitle.value = '';
  clipWorkflow.value = 'piano_solo';
  longEnd.focus({preventScroll:true});
});

function routeFiles(files) {
  if (!files.length) return;
  if (!sourceMode() || (!longActive && midiSupported && [...files].every(item => /\.midi?$/i.test(item.name)))) {
    addFiles(files);
  }
  else if (files.length === 1) openLongSource(files[0]);
  else {
    uploadNotice.hidden = false;
    uploadNotice.textContent = '請一次選擇一份來源音檔來框選範圍。';
  }
}
standardMode.addEventListener('click', () => setImportMode(false));
longMode.addEventListener('click', () => setImportMode(true));
trimImport.addEventListener('change', () => setImportMode(false));
drop.addEventListener('click', () => file.click());
file.addEventListener('change', () => { routeFiles(file.files); file.value = ''; });
document.addEventListener('dragover', event => {
  if (!event.dataTransfer.types.includes('Files')) return;
  event.preventDefault();
  event.dataTransfer.dropEffect = 'copy';
});
drop.addEventListener('dragover', () => drop.classList.add('drag'));
drop.addEventListener('dragleave', () => drop.classList.remove('drag'));
document.addEventListener('drop', event => {
  if (!event.dataTransfer.files.length) return;
  event.preventDefault();
  drop.classList.remove('drag');
  routeFiles(event.dataTransfer.files);
});
// The preview and ZIP reuse the same rendered mix, with no extra browser gain.
const {glowOpen, glowPanel, glowMix, glowTone, glowMaster, glowMasterRow, glowMasterValue, glowLive, glowLiveStatus,
  glowRender, glowDownload, glowStatus, glowProgress, stemRoll, stemRollControl, showStemRoll} = elements;
const glowLayers = [...glowMix.querySelectorAll('.glow-row')].map(row => ({
  name:row.dataset.layer, toggle:row.querySelector('input[type="checkbox"]'),
  gain:row.querySelector('input[type="range"]'), level:row.querySelector('output'),
}));
const glowDefaults = {piano:18, drums:-6, bass:-6, other:-6};
let glowMasterSupported = false;
const glowDrafts = new Map();

function updateGlowButton() {
  const job = activeJob;
  const eligible = glowSupported && job?.state === 'done' && job.original &&
    !job.preview_range && !['midi_import', 'piano_solo'].includes(job.workflow) && job.tracks?.length;
  glowPanel.hidden = glowOpen.hidden = !eligible;
  glowLive.hidden = !glowLiveSupported;
  if (!eligible || glowSession?.id === activeId && glowSession.revision === job.revision) return;
  clearGlow();
  glowPanel.hidden = glowOpen.hidden = false;
  const session = {id:activeId, path:jobUrl + '/pianoglow', revision:job.revision, enabled:false,
    abort:new AbortController(), blocks:new Map(), scheduled:new Map(), channels:[], previewSequence:0};
  glowSession = session;
  glowMasterRow.hidden = !glowMasterSupported;
  glowMaster.value = glowMasterSupported ? '-6' : '0';
  glowTone.value = 'yamaha';
  for (const layer of glowLayers) {
    layer.toggle.checked = layer.name === 'piano' || job.workflow !== 'piano_solo';
    layer.gain.value = glowDefaults[layer.name];
  }
  session.initializing = true;
  showGlow(session);
  void loadGlowPackage(session);
}

function glowSettings() {
  return Object.fromEntries(glowLayers.map(layer => [
    layer.name, layer.toggle.checked ? Number(layer.gain.value) : null,
  ]));
}

function stopGlowSources(session) {
  const sources = [...session.scheduled.values()].flat();
  session.scheduled.clear();
  session.anchor = null;
  for (const source of sources) source.stop();
}

function clearGlow() {
  const session = glowSession;
  if (session) {
    glowSession = null;
    if (session.enabled) balance.value = session.previousBalance ?? mixSettings.balance;
    session.abort.abort();
    clearTimeout(session.packageTimer);
    clearTimeout(session.previewTimer);
    stopGlowSources(session);
    for (const channel of session.channels) channel.disconnect();
  }
  glowLiveStatus.textContent = '';
  glowStatus.textContent = '';
  glowPanel.hidden = glowOpen.hidden = true;
  stemRoll.hidden = stemRollControl.hidden = true;
}

function syncGlowGains(session) {
  const settings = glowSettings();
  const now = mixer?.context.currentTime;
  session.channels.forEach((channel, i) => {
    const name = glowLayers[i].name;
    const gain = settings[name];
    const adjustment = name === 'piano' ? session.preview?.adjustment || 0 : 0;
    channel.gain.setTargetAtTime(gain === null ? 0 : gainFor(gain + adjustment), now, 0.012);
  });
}

function showGlow(session) {
  const result = session.packageResult;
  const working = result?.state === 'working';
  const preparing = session.preparing;
  const settings = glowSettings();
  const ready = result?.state === 'ready' && (result.tone ?? 'classic') === glowTone.value &&
    glowLayers.every(({name}) => settings[name] === result.settings[name]) &&
    (!glowMasterSupported || result.mix_format === session.mixFormat && result.master_db === Number(glowMaster.value));
  glowTone.disabled = !!(session.initializing || preparing);
  glowLive.disabled = !!(session.initializing || (working && !session.enabled));
  glowLive.textContent = session.enabled ? '只聽原音／MIDI' : '啟用混音';
  glowLive.setAttribute('aria-pressed', String(session.enabled));
  glowRender.disabled = !!(session.initializing || working || preparing || Object.values(settings).every(gain => gain === null));
  glowProgress.hidden = !(working || preparing);
  glowProgress.value = (preparing ? session.previewProgress : result?.percent) || 0;
  glowDownload.hidden = !ready;
  glowOpen.disabled = glowRender.disabled && !ready;
  glowOpen.textContent = working ? '正在製作 PianoGlow ZIP' : ready ? '下載 PianoGlow ZIP' : '匯出 PianoGlow ZIP';
  glowMasterValue.value = glowMaster.value + ' dB';
  glowMaster.style.setProperty('--fill', (Number(glowMaster.value) + 24) / 24 * 100 + '%');
  for (const layer of glowLayers) {
    const gain = settings[layer.name];
    layer.gain.disabled = gain === null;
    layer.gain.style.setProperty('--fill', (Number(layer.gain.value) + 45) / 63 * 100 + '%');
    layer.level.value = gain === null ? '靜音' : (gain > 0 ? '+' : '') + gain + ' dB';
    layer.gain.setAttribute('aria-valuetext', layer.level.value);
  }

  glowStatus.hidden = !(ready || working || result?.state === 'error');
  glowStatus.classList.toggle('error', result?.state === 'error');
  glowStatus.textContent = ready ? '已依目前設定製作匯出檔。' : result?.stage || '';
  if (ready) {
    const media = session.path + '/' + result.token;
    glowDownload.href = media + '.zip';
    if (session.downloadWhenReady) {
      session.downloadWhenReady = false;
      glowDownload.click();
    }
  }
  stemRollControl.hidden = !session.preview?.peaks;
  drawStemRoll();
}

async function loadGlowPackage(session, options) {
  try {
    const result = await fetchJson(session.path, {...options, signal:session.abort.signal});
    if (glowSession !== session) return;
    if (session.initializing) {
      const draft = glowDrafts.get(session.id);
      session.mixFormat = result.mix_format_current;
      session.cymbalHz = result.cymbal_hz;
      session.cymbalDb = result.cymbal_db;
      glowMaster.value = draft?.master ?? result.default_master_db ?? 0;
      glowTone.options[0].disabled = !result.yamaha_available;
      glowTone.value = draft && (!glowTone.options[0].disabled || draft.tone !== 'yamaha')
        ? draft.tone : result.default_tone ?? 'classic';
      for (const layer of glowLayers) {
        const settings = draft?.settings ?? (glowMasterSupported ? result.default_settings : null);
        if (settings) layer.toggle.checked = settings[layer.name] !== null;
        layer.gain.value = draft?.gains[layer.name] ?? settings?.[layer.name] ?? glowDefaults[layer.name];
      }
      session.initializing = false;
      glowLiveStatus.textContent = glowLiveSupported ? '從主播放器播放。首次混音可能需要分軌。' : '';
    }
    session.packageResult = result;
    showGlow(session);
    if (result.state === 'working') session.packageTimer = setTimeout(() => loadGlowPackage(session), 750);
  } catch (err) {
    if (glowSession !== session) return;
    session.initializing = false;
    session.downloadWhenReady = false;
    session.packageResult = {state:'error', stage:err.message};
    showGlow(session);
  }
}

function finishGlowLive(session, message) {
  session.enabled = false;
  session.preparing = false;
  session.autoPlay = false;
  session.previewSequence++;
  clearTimeout(session.previewTimer);
  stopGlowSources(session);
  balance.value = session.previousBalance ?? mixSettings.balance;
  syncMidi(true);
  updateMixer();
  glowLiveStatus.textContent = message;
  showGlow(session);
}

async function loadGlowPreview(session, tone, begin = false) {
  const path = session.path + '/preview';
  if (begin) session.previewSequence++;
  const sequence = session.previewSequence;
  try {
    const options = begin ? {method:'POST', headers:{...localPost, 'Content-Type':'application/json'},
      body:JSON.stringify({revision:session.revision, tone})} : null;
    const data = await fetchJson(options ? path : path + '?tone=' + tone, {...options, signal:session.abort.signal});
    if (glowSession !== session || !session.enabled || sequence !== session.previewSequence) return;
    session.previewProgress = data.percent;
    if (data.state === 'working') {
      glowLiveStatus.textContent = data.stage;
      session.previewTimer = setTimeout(() => loadGlowPreview(session, tone), 650);
    } else if (data.state === 'ready') {
      session.preparing = false;
      session.preview = data;
      session.blocks.clear();
      if (!session.channels.length) {
        session.channels = glowLayers.map(({name}) => {
          const gain = mixer.context.createGain();
          gain.gain.value = 0;
          if (name === 'drums' && session.cymbalHz) {
            const shelf = mixer.context.createBiquadFilter();
            shelf.type = 'highshelf';
            shelf.frequency.value = session.cymbalHz;
            shelf.gain.value = session.cymbalDb;
            gain.connect(shelf).connect(mixer.glow);
          } else gain.connect(mixer.glow);
          return gain;
        });
      }
      syncGlowGains(session);
      glowLiveStatus.textContent = '拖動滑桿或切換聲部，播放中的混音會立即更新。';
      syncGlowLive(true);
    } else {
      throw Error(data.stage || '找不到即時混音音訊，請重新試聽。');
    }
    showGlow(session);
  } catch (err) {
    if (glowSession === session && session.enabled && sequence === session.previewSequence) finishGlowLive(session, err.message);
  }
}

function fetchGlowBlock(session, index) {
  const preview = session.preview;
  const entry = {};
  session.blocks.set(index, entry);
  fetch(session.path + '/preview/' + preview.tone + '/' + session.revision + '/' + index,
    {signal:session.abort.signal}).then(response => {
    if (!response.ok) throw Error(response.status);
    return response.arrayBuffer();
  }).then(data => {
    if (glowSession !== session || !session.enabled || session.blocks.get(index) !== entry) return;
    const samples = new Int16Array(data);
    const frames = samples.length / (preview.layers.length * 2);
    if (!Number.isInteger(frames) || !frames) throw Error('Invalid audio block');
    entry.buffers = preview.layers.map((_, layer) => {
      const buffer = mixer.context.createBuffer(2, frames, preview.rate);
      const left = buffer.getChannelData(0);
      const right = buffer.getChannelData(1);
      for (let i = 0, offset = layer * frames * 2; i < frames; i++, offset += 2) {
        left[i] = samples[offset] / 32768;
        right[i] = samples[offset + 1] / 32768;
      }
      return buffer;
    });
    syncGlowLive();
  }).catch(() => {
    if (glowSession === session && session.enabled && session.blocks.get(index) === entry) {
      entry.failed = true;
      if (index === Math.floor(currentPosition() / preview.seconds)) {
        finishGlowLive(session, '即時混音音訊暫時無法播放，請重新試聽。');
      }
    }
  });
}

function syncGlowLive(force = false) {
  const session = glowSession;
  if (!session?.enabled) return;
  const wasAudible = session.scheduled.size > 0;
  const running = originalPlaying && !audio.paused && !audio.seeking && !audio.ended && audio.readyState >= 3;
  if (force || !running) stopGlowSources(session);
  const preview = session.preview;
  if (session.preparing || !preview) {
    if (wasAudible) updateMixer();
    return;
  }
  const now = mixer.context.currentTime;
  const position = currentPosition();
  const {seconds, rate, frames} = preview;
  const count = Math.ceil(frames / (rate * seconds));
  const index = Math.floor(position / seconds);
  if (index >= count) {
    if (force && wasAudible) updateMixer();
    return;
  }
  if (session.anchor && Math.abs(position - (session.anchor.position + now - session.anchor.now)) > .18) stopGlowSources(session);
  for (const key of session.blocks.keys()) {
    if (key < index - 1 || key > index + 1) session.blocks.delete(key);
  }
  for (const block of [index, index + 1]) {
    if (block >= count) break;
    if (!session.blocks.has(block)) fetchGlowBlock(session, block);
  }
  if (session.blocks.get(index)?.failed) {
    finishGlowLive(session, '即時混音音訊暫時無法播放，請重新試聽。');
    return;
  }
  if (!running) {
    if (session.autoPlay && session.blocks.get(index)?.buffers) {
      session.autoPlay = false;
      playAudio();
    }
    if (wasAudible) updateMixer();
    return;
  }
  session.autoPlay = false;
  if (!session.anchor && session.blocks.get(index)?.buffers) session.anchor = {position, now};
  if (!session.anchor) {
    if (wasAudible) updateMixer();
    return;
  }
  for (const block of [index, index + 1]) {
    const buffers = session.blocks.get(block)?.buffers;
    if (!buffers || session.scheduled.has(block)) continue;
    const anchor = session.anchor;
    const when = anchor.now + block * seconds - anchor.position;
    const offset = Math.max(0, now - when);
    if (offset >= buffers[0].duration) continue;
    const sources = buffers.map((buffer, lane) => {
      const source = mixer.context.createBufferSource();
      source.buffer = buffer;
      source.connect(session.channels[lane]);
      source.start(Math.max(now, when), offset);
      return source;
    });
    session.scheduled.set(block, sources);
    sources[0].onended = () => {
      if (session.scheduled.get(block) === sources) {
        session.scheduled.delete(block);
        if (!session.scheduled.size) updateMixer();
      }
    };
  }
  if (wasAudible !== (session.scheduled.size > 0)) updateMixer();
}

function drawStemRoll() {
  const preview = glowSession?.preview;
  if (!preview?.peaks || !showStemRoll.checked) {
    stemRoll.hidden = true;
    return;
  }
  stemRoll.hidden = false;
  const {ctx, width, height} = surface(stemRoll);
  const {start, size} = windowRange();
  const area = width - 43;
  const heightPerLane = height / 3;
  const position = currentPosition();
  ctx.font = rulerFont;
  ctx.textBaseline = 'middle';
  const labels = {drums:'鼓組', bass:'貝斯', other:'其他'};
  for (const [lane, name] of ['drums', 'bass', 'other'].entries()) {
    const y = (lane + .5) * heightPerLane;
    ctx.fillStyle = canvasColors.time;
    ctx.fillText(labels[name], 4, y);
    const levels = preview.peaks[name];
    ctx.fillStyle = colors[lane + 1];
    ctx.globalAlpha = .38;
    for (let x = 0; x < area; x += 2) {
      const i = Math.floor((start + x / area * size) / preview.backing_duration * levels.length);
      const bar = Math.min(heightPerLane - 3, (levels[i] ?? 0) * (heightPerLane - 3));
      ctx.fillRect(43 + x, y - bar / 2, 1.5, bar);
    }
    ctx.globalAlpha = 1;
  }
  if (position >= start && position <= start + size) {
    ctx.fillStyle = canvasColors.cursor;
    ctx.fillRect(Math.min(width - 1, 43 + (position - start) / size * area), 0, 1.5, height);
  }
}

glowOpen.addEventListener('click', () => {
  glowPanel.scrollIntoView({block:'nearest'});
  if (!glowDownload.hidden) glowDownload.click();
  else if (glowSession && !glowRender.disabled) {
    glowSession.downloadWhenReady = true;
    glowRender.click();
  }
});
showStemRoll.addEventListener('change', drawStemRoll);
function beginGlow(session, autoPlay, selectMix = false) {
  startMixer();
  if (!mixer) {
    glowLiveStatus.textContent = '此瀏覽器無法即時混音，可製作 ZIP 後試聽。';
    return;
  }
  session.previousBalance = balance.value;
  session.bypass = false;
  session.enabled = session.preparing = true;
  session.autoPlay = autoPlay;
  audio.pause();
  if (beforeEdit.checked) {
    beforeEdit.checked = false;
    chooseMode(mode);
  }
  glowLiveStatus.textContent = '準備即時分軌試聽…';
  if (selectMix) balance.value = '100';
  setMidiSynced(false);
  midiAudio.pause();
  updateMixer();
  showGlow(session);
  void loadGlowPreview(session, glowTone.value, true);
}

glowLive.addEventListener('click', () => {
  const session = glowSession;
  if (!session) return;
  if (session.enabled) {
    session.bypass = true;
    finishGlowLive(session, '目前使用一般原音／MIDI 試聽。');
  } else beginGlow(session, !audio.paused, true);
});
function onGlowInput(event) {
  const session = glowSession;
  if (!session || session.initializing) return;
  session.downloadWhenReady = false;
  glowDrafts.set(session.id, {tone:glowTone.value, master:glowMaster.value, settings:glowSettings(),
    gains:Object.fromEntries(glowLayers.map(layer => [layer.name, Number(layer.gain.value)]))});
  if (event.target !== glowTone && glowLiveSupported && !session.enabled && !glowLive.disabled) {
    if (!audio.paused) beginGlow(session, true, true);
    else {
      session.bypass = false;
      balance.value = '100';
    }
  }
  if (session.enabled) syncGlowGains(session);
  updateMixer();
  showGlow(session);
}
glowMix.addEventListener('input', onGlowInput);
glowMaster.addEventListener('input', onGlowInput);
glowTone.addEventListener('change', () => {
  const session = glowSession;
  if (!session?.enabled) return;
  stopGlowSources(session);
  session.preparing = true;
  session.autoPlay = !audio.paused;
  audio.pause();
  session.previewProgress = 0;
  session.blocks.clear();
  updateMixer();
  showGlow(session);
  void loadGlowPreview(session, glowTone.value, true);
});
glowRender.addEventListener('click', () => {
  const session = glowSession;
  if (!session) return;
  session.packageResult = {state:'working', stage:'準備 PianoGlow ZIP'};
  showGlow(session);
  void loadGlowPackage(session, {method:'POST', headers:{...localPost, 'Content-Type':'application/json'},
    body:JSON.stringify({revision:session.revision, settings:glowSettings(), tone:glowTone.value,
      ...(glowMasterSupported ? {master_db:Number(glowMaster.value)} : {})})});
});

fetchJson('/analysis-styles?details=1').then(config => {
  previewExtension = config.indexed_audio ? 'm4a' : 'mp3';
  const supported = Array.isArray(config) ? config : config.styles;
  if (config.studio_version && config.studio_version !== elements.buildVersion.textContent) {
    elements.versionNotice.textContent = '目前服務為 ' + config.studio_version + '，頁面為 ' +
      elements.buildVersion.textContent + '。請先複製提示詞，等工作完成後關閉原啟動視窗，再重開 MIDI Studio 並重新整理。';
    elements.versionNotice.hidden = false;
    elements.buildVersion.textContent = config.studio_version;
    elements.buildTime.hidden = true;
  }
  previewBatch = config.preview_batch === true;
  supportedStyles = supported.filter(style => style in styles && (style !== 'anime_steady' || !previewBatch));
  for (const option of document.querySelectorAll('option[value="groove_beta"], option[value="anime_steady"]')) {
    option.hidden = option.disabled = !supportedStyles.includes(option.value);
  }
  previewSupported = config.preview_seconds === 30;
  previewSelectionSupported = config.preview_selection === true;
  midiSupported = config.midi_import === true;
  jobControlsSupported = config.job_controls === true;
  cacheSupported = config.session_cache === true;
  glowSupported = config.pianoglow_export === true;
  glowLiveSupported = config.live_glow_mix === true;
  glowMasterSupported = config.glow_master === true;
  completedActionsSupported = config.completed_actions === true;
  updateCompletedActions();
  updateGlowButton();
  openCache.hidden = !cacheSupported;
  if (midiSupported) {
    file.accept += ',.mid,.midi';
  }
  trimImportLabel.hidden = previewClip.hidden = !previewSupported;
  setImportMode(longActive);
  updateComparison();
}).catch(() => {}).finally(refresh);
