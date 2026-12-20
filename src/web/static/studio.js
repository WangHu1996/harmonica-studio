'use strict';

const el = id => document.getElementById(id);
const onExport = location.pathname === '/export';
const jobs = {
  midi: '生成 MIDI', csv: '导出 CSV', preview: '样式预览', clip:'带声样片', sheet_png: '导出简谱 PNG',
  sheet: '导出简谱 PDF', video: '导出伴奏视频', record: '导出录音视频',
  alpha: '导出透明字幕', export: '一键导出'
};
const jobButtons = [...document.querySelectorAll('[data-job]')];
const exportChecks = [...document.querySelectorAll('[name=export]')];
const dirKinds = new Set(['folder', 'out']);
const picker = el('picker');
let state;
let acting = false;
let closed = false;
let polling = false;
let pickerKind;
let listing;
let browseVersion = 0;
let previousBacking = '';
let fileListKey;
let displayedBackground = '';

el('projectView').hidden = onExport;
el('exportView').hidden = !onExport;
if (onExport) el('exportBackground').append(el('backgroundLabel'), el('backgroundPath'));
el(onExport ? 'exportTab' : 'projectTab').setAttribute('aria-current', 'page');
document.title = `口琴工作台 · Harmonica Studio · ${onExport ? '导出' : '工程'}`;

async function request(route, body) {
  const options = body === undefined ? {} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json', 'X-Studio-Key': state.key},
    body: JSON.stringify(body)
  };
  const result = await fetch('/studio/' + route, options);
  const data = await result.json();
  if (!result.ok) throw new Error(data.error || '操作失败。');
  return data;
}

function showError(message) {
  el('error').textContent = message;
  el('error').hidden = !message;
}

function applyForm() {
  for (const [key, value] of Object.entries(state.fields)) el(key).value = value;
  displayedBackground = state.fields.background;
  el('score_font').replaceChildren(...Object.entries(state.score_fonts).map(([id, label]) => new Option(label, id)));
  for (const [key, value] of Object.entries(state.settings)) {
    if (key === 'badge') el(key).checked = value;
    else el(key).value = value;
  }
  el('singleTrack').checked = Boolean(state.fields.original && state.fields.original === state.fields.backing);
  previousBacking = el('singleTrack').checked ? '' : state.fields.backing;
}

function config() {
  const fields = {};
  for (const key of Object.keys(state.fields)) fields[key] = el(key).value.trim();
  fields.folder = state.fields.folder;
  if (el('singleTrack').checked) fields.backing = fields.original;
  const settings = {};
  for (const key of Object.keys(state.settings)) settings[key] = el(key).value;
  settings.font_size = el('font_size').valueAsNumber;
  settings.fps = Number(settings.fps);
  settings.badge = el('badge').checked;
  return {fields, settings};
}

function selectedExports() {
  return exportChecks.filter(input => input.checked && !input.disabled).map(input => input.value);
}

function setLink(id, href) {
  const link = el(id);
  if (href) {
    link.href = href;
    link.removeAttribute('aria-disabled');
  } else {
    link.removeAttribute('href');
    link.setAttribute('aria-disabled', 'true');
  }
}

function renderFiles(busy) {
  const {project_id, files, preview} = state;
  const key = JSON.stringify([project_id, files, preview, busy]);
  if (key === fileListKey) return;
  fileListKey = key;
  el('emptyFiles').hidden = files.length > 0;
  const rows = files.map(file => {
    const row = document.createElement('li');
    const name = document.createElement('span');
    name.textContent = file.name;
    const action = document.createElement('button');
    action.textContent = '打开';
    action.disabled = busy;
    action.setAttribute('aria-label', '打开 ' + file.name);
    action.onclick = () => perform(async () => {
      state = await request('open-artifact', {project_id, id: file.id});
    });
    row.append(name, action);
    return row;
  });
  el('files').replaceChildren(...rows);
  if (preview && el('preview').getAttribute('src') !== preview) el('preview').src = preview;
  if (!preview) el('preview').removeAttribute('src');

}

function render() {
  if (!state) return;
  const {ready, midi, calibrated, review, practice, job, folder_exists, out_exists, record_exists} = state;
  const busy = closed || acting || Boolean(job?.running);
  const changedOut = el('out').value.trim() !== state.fields.out;
  el('projectFields').disabled = busy;
  el('exportBackground').disabled = busy || !folder_exists;
  const background = el('background');
  // 同步同一工程的另一页已保存的路径，同时保留当前输入框里尚未提交的编辑。
  if (background.value === displayedBackground || background.value.trim() === state.fields.background) {
    background.value = displayedBackground = state.fields.background;
  }
  el('openProject').disabled = !el('folder').value.trim();
  el('applyOut').disabled = !changedOut;
  el('backing').disabled = el('singleTrack').checked;
  document.querySelector('[data-browse=backing]').disabled = el('singleTrack').checked;
  el('exportOptions').disabled = busy || !ready;
  el('exportTasks').disabled = busy || !ready;
  el('exportHint').hidden = ready;
  el('exportSong').textContent = state.fields.title;
  el('scoreWarning').textContent = state.score_warning;
  el('scoreWarning').hidden = !state.score_warning;
  el('midiState').textContent = changedOut ? '输出目录待应用' :
    calibrated ? (midi ? '整曲已校准，禁止重新生成' : '整曲已校准，MIDI 文件缺失') :
    midi ? (ready ? '已有 MIDI，待校准' : '已有 MIDI，时间表缺失') :
    ready ? '已有时间表，MIDI 文件缺失' : '尚未生成';
  el('midiState').dataset.status = changedOut ? '' : calibrated ? 'calibrated' : midi ? 'exists' : '';
  setLink('reviewTab', busy || changedOut ? null : review);
  setLink('practiceTab', busy || changedOut ? null : practice);
  const hasRecord = record_exists || el('useMix').checked;
  exportChecks.find(input => input.value === 'record').disabled = !hasRecord;
  for (const button of jobButtons) {
    const name = button.dataset.job;
    button.disabled = busy || (name === 'midi' ? !folder_exists || (calibrated && !changedOut) :
      !ready || changedOut || (name === 'record' && !hasRecord) ||
      (name === 'export' && !selectedExports().length));
    if (name === 'midi') button.textContent = !changedOut && (midi || ready) ? '重新生成 MIDI' : '生成 MIDI';
  }
  el('showOut').disabled = busy || changedOut || !out_exists;
  el('transcribe').disabled = busy || !folder_exists;
  el('quit').disabled = busy;
  el('task').hidden = !job;
  if (job) {
    el('taskTitle').textContent = jobs[job.kind];
    el('progress').value = job.progress;
    el('percent').textContent = job.progress + '%';
    el('taskMessage').textContent = job.error || job.message;
    el('taskMessage').classList.toggle('error', Boolean(job.error));
    const logs = job.logs.join('\n');
    if (el('logs').textContent !== logs) el('logs').textContent = logs;
    el('logBox').hidden = !logs;
  }
  renderFiles(busy);
  if (onExport) VideoPreview.update(state);
}

async function perform(action) {
  if (!state || acting || closed || state.job?.running) return;
  acting = true;
  showError('');
  render();
  try {
    await action();
  } catch (error) {
    showError(error.message);
  } finally {
    acting = false;
    render();
  }
}

async function refresh() {
  if (closed || acting || polling) return;
  polling = true;
  const previous = state;
  try {
    const next = await request('state');
    if (acting || state !== previous) return;
    state = next;
    if (!previous || previous.fields.folder !== next.fields.folder || previous.fields.out !== next.fields.out) {
      applyForm();
    }
    render();
  } catch (error) {
    showError('无法连接本地工作台。');
  } finally {
    polling = false;
  }
}

async function openProject(folder, reveal = false) {
  state = await request('open', {folder, reveal});
  applyForm();
}

function applySavedPaths() {
  el('out').value = state.fields.out;
  el('background').value = displayedBackground = state.fields.background;
}

async function saveConfig() {
  const values = config();
  if (JSON.stringify(values.fields) !== JSON.stringify(state.fields) ||
      JSON.stringify(values.settings) !== JSON.stringify(state.settings)) {
    state = await request('config', values);
    applySavedPaths();
  }
}

async function saveAsset(kind) {
  const value = el(kind).value.trim();
  const fields = {[kind]: value};
  if (kind === 'original' && el('singleTrack').checked) fields.backing = value;
  if (Object.keys(fields).some(key => fields[key] !== state.fields[key])) {
    state = await request('config', {project_id: state.project_id, fields});
  }
  for (const key of Object.keys(fields)) el(key).value = state.fields[key];
  if (kind === 'background') displayedBackground = state.fields.background;
}

el('transcribe').onclick = () => perform(async () => {
  await saveConfig();
  if (!state.fields.original) throw Error('请先选择原曲。');
  location.assign('/transcribe');
});

async function generateMidi() {
  // 先应用输入并读取目标目录的实际状态，手动改过输出目录时也能正确提示。
  state = await request('config', config());
  applySavedPaths();
  if (state.calibrated) throw new Error('整曲 MIDI 已校准，不能重新生成。可使用新的输出目录。');
  const replace = state.midi || state.ready;
  if (replace && !confirm('输出目录已有 MIDI 或时间表。继续生成会先备份旧工程文件，确认继续？')) return;
  state = await request('job', {kind: 'midi', project_id: state.project_id, replace});
}

function startJob(kind) {
  if (kind === 'midi') return perform(generateMidi);
  const values = config();
  const selected = selectedExports();
  if (kind === 'export' && !state.calibrated &&
      !confirm('整曲尚未确认校准。是否导出当前保存的版本？')) return;
  const title = (values.fields.title || state.fields.title).replace(/[\\/:*?"<>|]/g, '').trim() || '未命名';
  const targets = {
    video: title + ' 伴奏视频.mp4', record: title + ' 录音视频.mp4',
    alpha: values.settings.channel === 'png' ? title + ' PNG序列' :
      title + ' 透明通道.' + values.settings.channel
  };
  if (targets[kind] && state.files.some(file => file.id === 'out/' + targets[kind]) &&
      !confirm('已存在 ' + targets[kind] + '。是否重新导出并覆盖？')) return;
  if (!el('font_size').checkValidity()) {
    showError('请输入 18 到 120 之间的字号。');
    el('font_size').reportValidity();
    return;
  }
  perform(async () => {
    state = await request('job', {...values, kind, selected,project_id:state.project_id,preview:VideoPreview.options()});
    applySavedPaths();
  });
}

async function browse(directory) {
  const version = ++browseVersion;
  const pathInput = el('pickerPath');
  pathInput.value = directory;
  el('pickerMessage').textContent = '正在读取目录…';
  el('chooseDir').disabled = true;
  el('pickerParent').disabled = true;
  el('pickerList').replaceChildren();
  try {
    const result = await request('browse', {kind: pickerKind, directory});
    if (version !== browseVersion || !picker.open) return;
    listing = result;
    if (pathInput.value === directory) pathInput.value = result.directory;
    el('pickerParent').disabled = result.parent === result.directory;
    el('chooseDir').disabled = false;
    el('pickerMessage').textContent = result.entries.length ? '' : '此目录没有可选项目。';
    el('pickerList').replaceChildren(...result.entries.map(entry => {
      const row = document.createElement('li');
      const button = document.createElement('button');
      button.textContent = entry.name + (entry.directory ? ' /' : '');
      button.onclick = () => entry.directory ? browse(entry.path) : choose(entry.path);
      row.append(button);
      return row;
    }));
  } catch (error) {
    if (version === browseVersion && picker.open) el('pickerMessage').textContent = error.message;
  }
}

async function applyChoice(kind, path) {
  if (kind === 'folder') return openProject(path);
  el(kind).value = path;
  if (kind === 'out') await saveConfig();
  else await saveAsset(kind);
}

function choose(path) {
  const kind = pickerKind;
  picker.close();
  perform(() => applyChoice(kind, path));
}

for (const button of document.querySelectorAll('[data-browse]')) {
  button.onclick = () => perform(async () => {
    const kind = button.dataset.browse;
    const result = await request('pick', {kind, path: el(kind).value.trim()});
    if (result.path) {
      await applyChoice(kind, result.path);
      return;
    }
    if (!result.directory) return; // 系统对话框已取消。
    pickerKind = kind;
    const label = document.querySelector(`label[for="${kind}"]`).textContent;
    el('pickerTitle').textContent = '选择' + label;
    el('chooseDir').hidden = !dirKinds.has(kind);
    el('pickerList').replaceChildren();
    picker.showModal();
    browse(result.directory);
  });
}
el('closePicker').onclick = () => picker.close();
el('pickerForm').onsubmit = event => {
  event.preventDefault();
  browse(el('pickerPath').value.trim());
};
el('pickerParent').onclick = () => browse(listing.parent);
el('pickerHome').onclick = () => browse('');
el('chooseDir').onclick = () => choose(listing.directory);
el('folder').oninput = render;
el('out').oninput = render;
el('openProject').onclick = () => perform(() => openProject(el('folder').value, true));
el('applyOut').onclick = () => perform(saveConfig);
el('folder').onkeydown = event => { if (event.key === 'Enter') el('openProject').click(); };
el('out').onkeydown = event => { if (event.key === 'Enter') el('applyOut').click(); };
for (const kind of ['score', 'original', 'backing', 'background', 'record']) {
  el(kind).onkeydown = event => { if (event.key === 'Enter') perform(() => saveAsset(kind)); };
}
el('singleTrack').onchange = () => {
  if (el('singleTrack').checked) {
    previousBacking = el('backing').value;
    el('backing').value = el('original').value;
  } else {
    el('backing').value = previousBacking;
  }
  render();
};
el('original').oninput = () => {
  if (el('singleTrack').checked) el('backing').value = el('original').value;
};
el('style').onchange = () => {
  el('font_size').value = {'默认': 60, '大字': 72, '紧凑': 52, '靠下': 62}[el('style').value];
};
for (const input of exportChecks) input.onchange = render;
for (const button of jobButtons) button.onclick = () => startJob(button.dataset.job);
el('showOut').onclick = () => perform(async () => {
  state = await request('show-folder', {});
});
el('quit').onclick = () => perform(async () => {
  await request('quit', {});
  closed = true;
  showError('本地工作台已停止，可以关闭此页面。');
});
for (const id of ['projectTab', 'reviewTab', 'practiceTab', 'exportTab']) {
  el(id).addEventListener('click', event => {
    const url = event.currentTarget.href;
    if (!url || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey ||
        event.currentTarget.getAttribute('aria-current') === 'page') return;
    if (!state || state.job?.running) return;
    event.preventDefault();
    perform(async () => {
      await saveConfig();
      location.assign(url);
    });
  });
}
addEventListener('pageshow', refresh);
addEventListener('focus', refresh);
setInterval(refresh, 900);
refresh();
