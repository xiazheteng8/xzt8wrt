/* Platform and image choices, including download links for historical releases. */
const formatNames = {
  img: 'IMG · 物理机 / 通用写盘',
  qcow2: 'QCOW2 · PVE / KVM',
  vmdk: 'VMDK · VMware',
  vdi: 'VDI · VirtualBox',
  vhdx: 'VHDX · Hyper-V',
};
const format = query.get('format');
let imageFormat = Object.hasOwn(formatNames, format) ? format : 'img';
let chosenVersion = query.get('version') === '25.12.2' ? '25.12.2' : 'latest';
let platformFilter = '';
let popularPolicy = null;

const selectorBox = document.createElement('div');
selectorBox.className = 'selector-box';
selectorBox.innerHTML = `
  <label>平台<select id="platform-select"></select></label>
  <label>型号<select id="model-select"></select></label>
  <label>源码版本<select id="source-version">
    <option value="latest">最新正式稳定版</option>
    <option value="25.12.2">ImmortalWrt 25.12.2</option>
  </select></label>`;
$('search-input').closest('.search').before(selectorBox);

const imagePicker = document.createElement('div');
imagePicker.id = 'image-format-row';
imagePicker.className = 'image-picker';
imagePicker.innerHTML = '<label>镜像格式<select id="image-format"></select></label>';
$('download-result').before(imagePicker);
for (const [key, name] of Object.entries(formatNames)) {
  $('image-format').add(new Option(name, key));
}

const installCard = document.createElement('section');
installCard.className = 'panel';
installCard.hidden = true;
installCard.innerHTML = `<div class="panel-head"><h2>首次安装 / 中间固件</h2></div>
<div class="config-body"><p id="intermediate-note"></p>
<a id="vendor-intermediate" class="primary" target="_blank" rel="noopener">Cudy 官方下载页 ↗</a>
<a href="https://www.cudy.com/blogs/faq/openwrt-software-download" target="_blank" rel="noopener" class="secondary">厂商 OpenWrt 中间固件说明 ↗</a>
<p class="mini-note">请按硬件批次、闪存容量和引导布局选择厂商镜像。</p></div>`;
$('downloads').after(installCard);

const versionRow = document.createElement('div');
versionRow.className = 'summary-row';
versionRow.innerHTML = '<span>version</span><strong id="modal-version"></strong>';
$('modal-profile').parentElement.after(versionRow);

const earlierRender = render;
const earlierDownload = renderDownload;
function syncSelectors() {
  const groups = [...new Set(DEVICES.map(d => d.platform))].sort();
  $('platform-select').replaceChildren(
    new Option('全部', ''),
    ...groups.map(value => new Option(value, value))
  );
  $('platform-select').value = platformFilter;
  $('model-select').replaceChildren(...DEVICES
    .filter(d => !platformFilter || d.platform === platformFilter)
    .map(d => new Option(d.name, deviceKey(d))));
  $('model-select').value = deviceKey(selected);
  $('source-version').value = chosenVersion;
  $('summary-source').textContent = $('source-version').selectedOptions[0].textContent;
  const isX86 = selected.platform === 'x86';
  $('image-format-row').hidden = !isX86;
  $('image-format').value = imageFormat;
  $('modal-version').textContent = chosenVersion;
  const params = new URLSearchParams(location.search);
  if (chosenVersion !== 'latest') params.set('version', chosenVersion);
  if (isX86 && imageFormat !== 'img') params.set('format', imageFormat);
  history.replaceState(null, '', location.pathname + '?' + params + location.hash);
  installCard.hidden = !selected.id.startsWith('cudy_tr3000');
  if (!installCard.hidden) {
    const variant = selected.id.includes('256mb') ? 'tr3000-256mb-1-0' : 'tr3000-1-0';
    $('vendor-intermediate').href = 'https://www.cudy.com/pages/download-center/' + variant;
    $('intermediate-note').textContent = selected.id.includes('ubootmod')
      ? '请先确认设备已完成对应的 U-Boot 改造。'
      : '从原厂系统迁移可能需要 Cudy 中间固件。请在厂商页面按 SN 和硬件版本确认。';
  }
}

function versionMatches(asset) {
  return chosenVersion === 'latest' || asset.name.startsWith('xzt8wrt-' + chosenVersion + '-');
}

function assetLink(asset, label, active) {
  const link = document.createElement('a');
  link.className = active ? 'primary' : 'secondary';
  link.href = asset.browser_download_url;
  link.target = '_blank';
  link.rel = 'noopener';
  link.textContent = label;
  return link;
}

function renderX86Download() {
  const flavor = customMode ? 'custom-' + signature : profile;
  const prefix = '-x86-generic-' + flavor;
  const combined = imageFormat === 'img' ? prefix + '.zip' : prefix + '-' + imageFormat + '.zip';
  const separate = prefix + '-' + imageFormat + '-';
  const candidates = asset => asset.name.endsWith(combined) ||
    (asset.name.includes(separate) && /-(bios|uefi)-(squashfs|ext4)\.zip$/.test(asset.name));
  const matched = releases.map(release => ({
    release, assets: (release.assets || []).filter(asset => versionMatches(asset) && candidates(asset)),
  })).find(entry => entry.assets.length);
  if (!matched) {
    emptyDownload('暂无匹配的镜像', '可切换镜像格式、源码版本，或使用 GitHub 自行构建。');
    return;
  }

  const box = document.createElement('div');
  box.className = 'download-item';
  const title = document.createElement('strong');
  const label = customMode ? '自选插件' : profile === 'full' ? '高大全版' : '精简版';
  title.textContent = 'x86_64 · ' + label;
  const meta = document.createElement('p');
  const assetVersion = matched.assets[0].name.split(prefix)[0].replace(/^xzt8wrt-/, '');
  meta.textContent = 'ImmortalWrt ' + assetVersion + ' · ' +
    new Date(matched.release.published_at).toLocaleDateString('zh-CN', {timeZone: 'Asia/Shanghai'});
  box.append(title, meta);
  const bundle = matched.assets.find(asset => asset.name.endsWith(combined));
  const format = imageFormat.toUpperCase();
  if (bundle) {
    const size = bundle.size ? ' · ' + Math.round(bundle.size / 1048576) + ' MiB' : '';
    box.append(assetLink(bundle, '下载 ' + format + ' 固件包 ↓' + size, true));
    const note = document.createElement('p');
    note.textContent = '解压后按启动方式和文件系统选择镜像。';
    box.append(note);
  } else {
    const recommended = matched.assets.find(asset => asset.name.endsWith('-uefi-ext4.zip')) || matched.assets[0];
    const variant = asset => (asset.name.includes('-uefi-') ? 'UEFI' : 'BIOS') +
      ' · ' + (asset.name.endsWith('-squashfs.zip') ? 'SquashFS' : 'ext4');
    box.append(assetLink(recommended, '下载 ' + variant(recommended) + ' ↓', true));
    if (matched.assets.length > 1) {
      const more = document.createElement('details');
      more.className = 'more';
      const summary = document.createElement('summary');
      summary.textContent = '其他启动方式和文件系统';
      more.append(summary);
      for (const asset of matched.assets.filter(asset => asset !== recommended)) {
        more.append(assetLink(asset, variant(asset) + ' ↓', false));
      }
      box.append(more);
    }
  }
  $('download-result').replaceChildren(box);
}

renderDownload = function () {
  if (popularPolicy && !customMode && repo.toLowerCase() === inferredRepo.toLowerCase() &&
      !popularPolicy.devices.some(d => d.uid === uid())) {
    emptyDownload('此型号支持自行构建', '请在自己的 Fork 编译此型号，然后从 Actions 下载。');
    return;
  }
  if (selected.platform === 'x86' && releaseLoaded && !releaseError && (!customMode || signature)) {
    renderX86Download();
    return;
  }
  const saved = releases;
  releases = releases.map(r => ({...r, assets: (r.assets || []).filter(versionMatches)}));
  try {
    earlierDownload();
  } finally {
    releases = saved;
  }
};

render = function () {
  window.xztPlatformFilter = platformFilter;
  earlierRender();
  syncSelectors();
  renderDownload();
};
$('platform-select').addEventListener('change', () => {
  platformFilter = $('platform-select').value;
  if (platformFilter && selected.platform !== platformFilter) {
    selected = DEVICES.find(d => d.platform === platformFilter);
  }
  $('search-input').value = '';
  filter = 'all';
  for (const button of document.querySelectorAll('[data-filter]')) {
    const active = button.dataset.filter === filter;
    button.classList.toggle('active', active);
    button.setAttribute('aria-pressed', String(active));
  }
  render();
});
$('model-select').addEventListener('change', () => {
  selected = DEVICES.find(d => deviceKey(d) === $('model-select').value) || selected;
  render();
});
$('source-version').addEventListener('change', () => {
  chosenVersion = $('source-version').value;
  render();
});
$('image-format').addEventListener('change', () => {
  imageFormat = $('image-format').value;
  render();
});
$('copy-params').addEventListener('click', event => {
  event.stopImmediatePropagation();
  copy(`platform: ${buildPlatform(selected)}\nprofile: ${profile}\n${selected.custom ? 'device: ' + uid() + '\n' : ''}version: ${chosenVersion}\nconfigure_only: false\n工作流：${base()}/actions/workflows/build.yml`);
}, true);
fetch('release-devices.json').then(response => {
  if (!response.ok) throw Error();
  return response.json();
}).then(policy => {
  popularPolicy = policy;
  renderDownload();
}).catch(() => {});
render();
