const $ = s => document.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function toast(msg, ok = true) {
  const el = document.createElement('div');
  el.className = 'toast align-items-center text-bg-' + (ok ? 'success' : 'danger');
  el.innerHTML = `<div class="d-flex"><div class="toast-body">${esc(msg)}</div>
    <button class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button></div>`;
  $('#toasts').appendChild(el);
  new bootstrap.Toast(el, { delay: 5000 }).show();
}

const api = async (url, method = 'GET', body, quiet = false) => {
  const r = await fetch(url, { method, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body) });
  const data = await r.json().catch(() => ({}));
  if (!r.ok && !quiet) { toast(data.error || 'Request failed', false); }
  return data;
};

const fmtSize = b => b ? (b / 1024 / 1024).toFixed(1) + ' MB' : '—';
const fmtDT = s => s || '—';

const _tableState = {};
function renderPagedTable(tbodyId, rows, renderRow, emptyHtml, pageSize = 10) {
  const tbody = document.getElementById(tbodyId);
  if (!tbody) return;
  const st = (_tableState[tbodyId] ||= { page: 1 });
  st.rows = rows;
  st.renderRow = renderRow;
  st.emptyHtml = emptyHtml;
  st.pageSize = pageSize;

  const total = rows.length;
  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  st.page = Math.min(Math.max(1, st.page), totalPages);
  const start = (st.page - 1) * pageSize;
  const slice = rows.slice(start, start + pageSize);

  tbody.innerHTML = slice.length ? slice.map(renderRow).join('') : emptyHtml;

  const wrap = tbody.closest('.table-responsive');
  const card = wrap?.closest('.card');
  if (!card) return;
  let pager = card.querySelector(`.table-pager[data-for="${tbodyId}"]`);
  if (!pager) {
    pager = document.createElement('div');
    pager.className = 'card-footer d-flex justify-content-between align-items-center py-2 table-pager';
    pager.dataset.for = tbodyId;
    wrap.insertAdjacentElement('afterend', pager);
  }
  const from = total ? start + 1 : 0;
  const to = Math.min(start + pageSize, total);
  pager.innerHTML = `
    <span class="text-secondary small">Showing ${from}–${to} of ${total}</span>
    <div class="btn-group btn-group-sm">
      <button class="btn btn-outline-secondary" data-dir="-1" ${st.page <= 1 ? 'disabled' : ''}>Prev</button>
      <span class="btn btn-outline-secondary disabled">Page ${st.page} / ${totalPages}</span>
      <button class="btn btn-outline-secondary" data-dir="1" ${st.page >= totalPages ? 'disabled' : ''}>Next</button>
    </div>`;
  pager.querySelectorAll('button[data-dir]').forEach(btn => {
    btn.onclick = () => {
      st.page += Number(btn.dataset.dir);
      renderPagedTable(tbodyId, st.rows, st.renderRow, st.emptyHtml, st.pageSize);
    };
  });
}

// ---- session / RBAC -------------------------------------------------------
const RANK = { viewer: 0, staff: 1, admin: 2 };
const ROLE_HELP = { viewer: 'read-only', staff: 'operator', admin: 'administrator' };
let ME = { role: 'viewer', username: '', user_id: null };
const can = role => (RANK[ME.role] ?? -1) >= RANK[role];

function applyRole() {
  const badge = { admin: 'text-bg-danger', staff: 'text-bg-primary', viewer: 'text-bg-secondary' }[ME.role] || 'text-bg-secondary';
  $('#whoami').innerHTML = `${esc(ME.username)} <span class="badge ${badge}" title="${ROLE_HELP[ME.role] || ''}">${esc(ME.role)}</span>`;
  document.querySelectorAll('[data-role]').forEach(el => el.classList.toggle('d-none', !can(el.dataset.role)));
}

async function loadStats() {
  const s = await api('/api/stats');
  $('#sRepos').textContent = s.repos;
  $('#sJobs').textContent = s.jobs;
  $('#sBackups').textContent = s.backups;
  $('#sOk').textContent = s.ok + ' / ' + (s.backups - s.ok);
  $('#sSize').textContent = fmtSize(s.size_bytes);
}

async function loadRepos() {
  const repos = await api('/api/repos');
  renderPagedTable('repoRows', repos, r => `
    <tr><td>${esc(r.name)}</td><td class="mono">${esc(r.path)}</td><td>${esc(r.encryption)}</td>
      <td>${r.jobs}</td><td>${fmtDT(r.last_check)}</td>
      <td class="text-nowrap">
        ${can('staff') ? `<button class="btn btn-sm btn-outline-info" title="Check" onclick="checkRepo(${r.id})"><i class="bi bi-shield-check"></i></button>` : ''}
        ${can('admin') ? `<button class="btn btn-sm btn-outline-danger" title="Delete" onclick="delRepo(${r.id})"><i class="bi bi-trash"></i></button>` : ''}
      </td></tr>`, '<tr><td colspan="6" class="text-center text-secondary">No repositories yet</td></tr>');
  $('#jobForm [name=repo_id]').innerHTML =
    repos.map(r => `<option value="${r.id}">${esc(r.name)} (${esc(r.path)})</option>`).join('');
}

function jobRunBtn(j) {
  if (j.last_status === 'success') return '';
  return `<button class="btn btn-sm btn-success" title="Run now" onclick="runJob(${j.id})"><i class="bi bi-play-fill"></i></button>`;
}

async function loadJobs() {
  const jobs = await api('/api/jobs');
  renderPagedTable('jobRows', jobs, j => `
    <tr><td>${esc(j.name)}</td><td>#${j.repo_id}</td><td class="mono">${esc(j.source_path)}</td>
      <td>${esc(j.compression)}</td><td>${fmtDT(j.last_run)}</td>
      <td><span class="badge badge-${esc(j.last_status || 'idle')}">${esc(j.last_status || 'idle')}</span></td>
      <td class="text-nowrap">
        ${can('staff') ? `${jobRunBtn(j)}
        <button class="btn btn-sm btn-outline-secondary" title="Archives" onclick="archives(${j.id})"><i class="bi bi-list"></i></button>
        <button class="btn btn-sm btn-outline-danger" title="Delete" onclick="delJob(${j.id})"><i class="bi bi-trash"></i></button>` : '<span class="text-secondary small">—</span>'}
      </td></tr>`, '<tr><td colspan="7" class="text-center text-secondary">No jobs yet</td></tr>');
}

function backupVerifyBtn(b) {
  if (b.status === 'verified') return '';
  return `<button class="btn btn-sm btn-outline-warning" title="Verify SHA-256" onclick="verify(${b.id})"><i class="bi bi-hash"></i></button>`;
}

function backupRestoreBtn(b) {
  if (b.status !== 'verified') {
    return `<button class="btn btn-sm btn-outline-secondary" title="Verify SHA-256 before restoring" disabled><i class="bi bi-download"></i></button>`;
  }
  return `<button class="btn btn-sm btn-outline-primary" title="Restore" data-archive="${esc(b.archive)}" data-status="${esc(b.status)}" onclick="restore(${b.job_id}, this)"><i class="bi bi-download"></i></button>`;
}

function backupDownloadBtn(b) {
  if (b.status !== 'verified') {
    return `<button class="btn btn-sm btn-outline-secondary" title="Verify SHA-256 before downloading ZIP" disabled><i class="bi bi-file-earmark-zip"></i></button>`;
  }
  return `<button class="btn btn-sm btn-outline-success" title="Download ZIP to device" data-archive="${esc(b.archive)}" data-status="${esc(b.status)}" onclick="downloadBackup(${b.id}, this)"><i class="bi bi-file-earmark-zip"></i></button>`;
}

async function loadBackups() {
  const backups = await api('/api/backups');
  renderPagedTable('backupRows', backups, b => `
    <tr><td class="mono">${esc(b.archive)}</td><td>${esc(b.job_name)}</td>
      <td>${fmtDT(b.started_at)}</td><td>${fmtDT(b.finished_at)}</td>
      <td>${fmtSize(b.size_bytes)}</td>
      <td class="mono text-truncate" style="max-width:180px" title="${esc(b.sha256 || '')}">${b.sha256 ? esc(b.sha256.slice(0, 12)) + '…' : '—'}</td>
      <td><span class="badge badge-${esc(b.status)}">${esc(b.status)}</span></td>
      <td class="text-nowrap">
        ${can('staff') ? `<button class="btn btn-sm btn-outline-info" title="Log" onclick="showLog(${b.id})"><i class="bi bi-terminal"></i></button>
        ${backupVerifyBtn(b)}
        ${backupRestoreBtn(b)}
        ${backupDownloadBtn(b)}` : '<span class="text-secondary small">—</span>'}
      </td></tr>`, '<tr><td colspan="8" class="text-center text-secondary">No backups yet</td></tr>');
}

async function checkRepo(id) {
  const r = await api(`/api/repos/${id}/check`, 'POST');
  toast(r.ok ? 'Repository check passed' : ('Check failed: ' + (r.err || r.out || r.rc)), r.ok);
}
async function delRepo(id) { if (confirm('Delete repository record?')) { await api('/api/repos/' + id, 'DELETE'); refreshAll(); } }
async function delJob(id) { if (confirm('Delete job?')) { await api('/api/jobs/' + id, 'DELETE'); refreshAll(); } }
async function runJob(id) {
  const r = await api(`/api/jobs/${id}/run`, 'POST');
  if (r.ok) {
    toast('Backup started');
    loadJobs();
    loadBackups();
    setTimeout(() => { loadJobs(); loadBackups(); loadStats(); }, 1500);
  }
}
function archives(id) {
  api(`/api/jobs/${id}/archives`).then(d => {
    $('#logTitle').textContent = 'Archives';
    $('#logBody').textContent = d.archives.map(a => `${a.name}  ${a.start || ''}`).join('\n') || ('err: ' + d.err);
    new bootstrap.Modal('#logModal').show();
  });
}
function showLog(id) {
  api(`/api/backups/${id}/log`).then(d => {
    $('#logTitle').textContent = 'Backup log';
    $('#logBody').textContent = d.log;
    new bootstrap.Modal('#logModal').show();
  });
}
async function verify(id) {
  const r = await api(`/api/backups/${id}/verify`, 'POST');
  toast(r.ok ? 'SHA-256 manifest matches — backup verified' :
    `Mismatch (${r.diffs ? r.diffs.length : 0} diffs)`, r.ok);
  loadBackups();
}
function restore(id, el) {
  if (el.dataset.status !== 'verified') {
    toast('Backup must be SHA-256 verified before restoring', false);
    return;
  }
  const archive = el.dataset.archive;
  if (!confirm('Restore archive "' + archive + '" into the sandboxed restore area?')) return;
  api('/api/restore', 'POST', { job_id: id, archive }).then(r => {
    if (!r.ok) return toast('Extract failed: ' + (r.error || r.err || r.out), false);
    toast(r.verified ? `Restored to ${r.target}. SHA-256: ${r.verified.matched}/${r.verified.checked} files match`
      : 'Restored to ' + r.target + ' (no manifest to verify)');
  });
}

async function downloadBackup(id, el) {
  if (el.dataset.status !== 'verified') {
    toast('Backup must be SHA-256 verified before downloading', false);
    return;
  }
  const archive = el.dataset.archive;
  toast('Preparing ZIP download…');
  const res = await fetch(`/api/backups/${id}/download`);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    toast(err.error || 'Download failed', false);
    return;
  }
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${archive}.zip`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
  loadLogs();
}

async function loadLogs() {
  const rows = await api('/api/verification/audit-logs', 'GET', undefined, true);
  if (!Array.isArray(rows)) return;
  const badgeFor = s => {
    if (['SUCCESS', 'VERIFIED', 'CREATED', 'LOGIN'].includes(s)) return 'bg-success';
    if (['FAILED', 'INCONSISTENT', 'DELETED', 'MISSING'].includes(s)) return 'bg-danger';
    if (['OUTDATED', 'INCOMPLETE'].includes(s)) return 'bg-warning text-dark';
    return 'bg-info text-dark';
  };
  renderPagedTable('auditLogRows', rows, a => `
    <tr>
      <td class="text-nowrap">${fmtDT(a.checked_at)}</td>
      <td><span class="badge bg-secondary">${esc(a.category)}</span></td>
      <td><span class="badge ${badgeFor(a.status)}">${esc(a.status)}</span></td>
      <td class="mono">${esc(a.archive || (a.backup_id ? '#' + a.backup_id : '—'))}</td>
      <td>${esc(a.details || '')}</td>
    </tr>`, '<tr><td colspan="5" class="text-center text-secondary">No audit logs yet</td></tr>');
}

async function loadUsers() {
  if (!can('admin')) return;
  const users = await api('/api/users');
  if (!Array.isArray(users)) return;
  renderPagedTable('userRows', users, u => `
    <tr><td>${esc(u.username)}${u.id === ME.user_id ? ' <span class="text-secondary small">(you)</span>' : ''}</td>
      <td><select class="form-select form-select-sm bg-body text-light" style="width:auto"
            onchange="setRole(${u.id}, this.value)" ${u.id === ME.user_id ? 'disabled' : ''}>
          ${['viewer', 'staff', 'admin'].map(r => `<option value="${r}"${r === u.role ? ' selected' : ''}>${r}</option>`).join('')}
        </select></td>
      <td>${fmtDT(u.created_at)}</td><td>${fmtDT(u.last_login)}</td>
      <td class="text-nowrap">
        <button class="btn btn-sm btn-outline-warning" title="Reset password" data-name="${esc(u.username)}" onclick="resetPw(${u.id}, this)"><i class="bi bi-key"></i></button>
        ${u.id === ME.user_id ? '' : `<button class="btn btn-sm btn-outline-danger" title="Delete" onclick="delUser(${u.id})"><i class="bi bi-trash"></i></button>`}
      </td></tr>`, '<tr><td colspan="5" class="text-center text-secondary">No users</td></tr>');
}

async function setRole(id, role) {
  const r = await api('/api/users/' + id, 'PATCH', { role });
  if (r.ok) toast('Role updated'); else loadUsers();
}
async function resetPw(id, el) {
  const pw = prompt('New password for ' + el.dataset.name);
  if (!pw) return;
  const r = await api('/api/users/' + id, 'PATCH', { password: pw });
  if (r.ok) toast('Password updated');
}
async function delUser(id) {
  if (!confirm('Delete this user?')) return;
  const r = await api('/api/users/' + id, 'DELETE');
  if (r.ok) { toast('User deleted'); loadUsers(); }
}

function bindPathSelect(selectSel, inputSel, paths) {
  const sel = $(selectSel);
  const inp = $(inputSel);
  sel.innerHTML = paths.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join('') +
    '<option value="__custom__">Custom path...</option>';
  const sync = () => {
    if (sel.value === '__custom__') {
      inp.classList.remove('d-none');
      if (paths.includes(inp.value)) inp.value = '';
      inp.focus();
    } else {
      inp.classList.add('d-none');
      inp.value = sel.value;
    }
  };
  sel.onchange = sync;
  sync();
}

async function loadPaths() {
  const p = await api('/api/paths', 'GET', undefined, true);
  bindPathSelect('#repoPathSelect', '#repoPathInput', p.repo_paths || []);
}

$('#jobFilePicker').addEventListener('change', async e => {
  const file = e.target.files[0];
  if (!file) return;
  const fd = new FormData();
  fd.append('file', file);
  const res = await fetch('/api/upload', { method: 'POST', body: fd });
  const data = await res.json().catch(() => ({}));
  if (!res.ok || !data.ok) {
    toast(data.error || 'File upload failed', false);
    return;
  }
  $('#jobSourceInput').value = data.path;
  toast('Selected file ready: ' + data.name);
});

async function refreshAll() {
  await Promise.all([loadStats(), loadRepos(), loadJobs(), loadBackups(), loadLogs(), loadPaths()]);
}

const repoEnc = $('#repoForm [name=encryption]');
const repoPass = $('#repoForm [name=passphrase]');
function syncRepoEnc() {
  const none = repoEnc.value === 'none';
  repoPass.disabled = none;
  repoPass.required = !none;
  if (none) repoPass.value = '';
}
repoEnc.addEventListener('change', syncRepoEnc);
syncRepoEnc();

$('#repoForm').addEventListener('submit', async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await api('/api/repos', 'POST', f);
  if (r.ok !== false && r.id) { toast('Repository created'); e.target.reset(); syncRepoEnc(); $('#repoModal').classList.remove('show'); document.querySelector('.modal-backdrop')?.remove(); loadRepos(); loadPaths(); }
  else toast('Create failed: ' + (r.err || r.error || r.out || ''), false);
});
$('#jobForm').addEventListener('submit', async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await api('/api/jobs', 'POST', f);
  if (r.ok) { toast('Job added'); e.target.reset(); $('#jobModal').classList.remove('show'); document.querySelector('.modal-backdrop')?.remove(); loadJobs(); loadLogs(); }
});
$('#userForm').addEventListener('submit', async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await api('/api/users', 'POST', f);
  if (r.ok) { toast('User created'); e.target.reset(); bootstrap.Modal.getInstance($('#userModal'))?.hide(); loadUsers(); }
});
$('#btnRefresh').onclick = refreshAll;
$('#btnLogout').onclick = async () => { await api('/api/logout', 'POST'); location.href = '/login'; };

(async () => {
  const me = await api('/api/me', 'GET', undefined, true);
  if (!me.ok) { location.href = '/login'; return; }
  ME = me;
  applyRole();
  await refreshAll();
  if (can('admin')) loadUsers();
  setInterval(() => { loadBackups(); loadJobs(); loadLogs(); }, 5000);
  setInterval(loadStats, 10000);
})();
