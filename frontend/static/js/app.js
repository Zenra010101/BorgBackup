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
  $('#repoRows').innerHTML = repos.map(r => `
    <tr><td>${esc(r.name)}</td><td class="mono">${esc(r.path)}</td><td>${esc(r.encryption)}</td>
      <td>${r.jobs}</td><td>${fmtDT(r.last_check)}</td>
      <td class="text-nowrap">
        ${can('staff') ? `<button class="btn btn-sm btn-outline-info" title="Check" onclick="checkRepo(${r.id})"><i class="bi bi-shield-check"></i></button>` : ''}
        ${can('admin') ? `<button class="btn btn-sm btn-outline-danger" title="Delete" onclick="delRepo(${r.id})"><i class="bi bi-trash"></i></button>` : ''}
      </td></tr>`).join('') || '<tr><td colspan="6" class="text-center text-secondary">No repositories yet</td></tr>';
  $('#jobForm [name=repo_id]').innerHTML =
    repos.map(r => `<option value="${r.id}">${esc(r.name)} (${esc(r.path)})</option>`).join('');
}

async function loadJobs() {
  const jobs = await api('/api/jobs');
  $('#jobRows').innerHTML = jobs.map(j => `
    <tr><td>${esc(j.name)}</td><td>#${j.repo_id}</td><td class="mono">${esc(j.source_path)}</td>
      <td>${esc(j.compression)}</td><td>${fmtDT(j.last_run)}</td>
      <td><span class="badge badge-${esc(j.last_status || 'idle')}">${esc(j.last_status || 'idle')}</span></td>
      <td class="text-nowrap">
        ${can('staff') ? `<button class="btn btn-sm btn-success" title="Run now" onclick="runJob(${j.id})"><i class="bi bi-play-fill"></i></button>
        <button class="btn btn-sm btn-outline-secondary" title="Archives" onclick="archives(${j.id})"><i class="bi bi-list"></i></button>
        <button class="btn btn-sm btn-outline-danger" title="Delete" onclick="delJob(${j.id})"><i class="bi bi-trash"></i></button>` : '<span class="text-secondary small">—</span>'}
      </td></tr>`).join('') || '<tr><td colspan="7" class="text-center text-secondary">No jobs yet</td></tr>';
}

async function loadBackups() {
  const backups = await api('/api/backups');
  $('#backupRows').innerHTML = backups.map(b => `
    <tr><td class="mono">${esc(b.archive)}</td><td>${esc(b.job_name)}</td>
      <td>${fmtDT(b.started_at)}</td><td>${fmtDT(b.finished_at)}</td>
      <td>${fmtSize(b.size_bytes)}</td>
      <td class="mono text-truncate" style="max-width:180px" title="${esc(b.sha256 || '')}">${b.sha256 ? esc(b.sha256.slice(0, 12)) + '…' : '—'}</td>
      <td><span class="badge badge-${esc(b.status)}">${esc(b.status)}</span></td>
      <td class="text-nowrap">
        ${can('staff') ? `<button class="btn btn-sm btn-outline-info" title="Log" onclick="showLog(${b.id})"><i class="bi bi-terminal"></i></button>
        <button class="btn btn-sm btn-outline-warning" title="Verify SHA-256" onclick="verify(${b.id})"><i class="bi bi-hash"></i></button>
        <button class="btn btn-sm btn-outline-primary" title="Restore" data-archive="${esc(b.archive)}" onclick="restore(${b.job_id}, this)"><i class="bi bi-download"></i></button>` : '<span class="text-secondary small">—</span>'}
      </td></tr>`).join('') || '<tr><td colspan="8" class="text-center text-secondary">No backups yet</td></tr>';
}

async function checkRepo(id) {
  const r = await api(`/api/repos/${id}/check`, 'POST');
  toast(r.ok ? 'Repository check passed' : ('Check failed: ' + (r.err || r.out || r.rc)), r.ok);
}
async function delRepo(id) { if (confirm('Delete repository record?')) { await api('/api/repos/' + id, 'DELETE'); refreshAll(); } }
async function delJob(id) { if (confirm('Delete job?')) { await api('/api/jobs/' + id, 'DELETE'); refreshAll(); } }
async function runJob(id) {
  const r = await api(`/api/jobs/${id}/run`, 'POST');
  if (r.ok) { toast('Backup started'); loadBackups(); }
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
  const archive = el.dataset.archive;
  if (!confirm('Restore archive "' + archive + '" into the sandboxed restore area?')) return;
  api('/api/restore', 'POST', { job_id: id, archive }).then(r => {
    if (!r.ok) return toast('Extract failed: ' + (r.error || r.err || r.out), false);
    toast(r.verified ? `Restored to ${r.target}. SHA-256: ${r.verified.matched}/${r.verified.checked} files match`
      : 'Restored to ' + r.target + ' (no manifest to verify)');
  });
}

async function loadLogs() {
  const logs = await api('/api/logs', 'GET', undefined, true);
  if (!Array.isArray(logs)) { $('#logBox').textContent = '(backup logs require staff access)'; return; }
  const latest = logs[0];
  if (!latest) { $('#logBox').textContent = '(no logs)'; return; }
  const d = await api('/api/logs/' + latest.name, 'GET', undefined, true);
  $('#logBox').textContent = d.content || '(empty)';
}

async function loadUsers() {
  if (!can('admin')) return;
  const users = await api('/api/users');
  if (!Array.isArray(users)) return;
  $('#userRows').innerHTML = users.map(u => `
    <tr><td>${esc(u.username)}${u.id === ME.user_id ? ' <span class="text-secondary small">(you)</span>' : ''}</td>
      <td><select class="form-select form-select-sm bg-body text-light" style="width:auto"
            onchange="setRole(${u.id}, this.value)" ${u.id === ME.user_id ? 'disabled' : ''}>
          ${['viewer', 'staff', 'admin'].map(r => `<option value="${r}"${r === u.role ? ' selected' : ''}>${r}</option>`).join('')}
        </select></td>
      <td>${fmtDT(u.created_at)}</td><td>${fmtDT(u.last_login)}</td>
      <td class="text-nowrap">
        <button class="btn btn-sm btn-outline-warning" title="Reset password" data-name="${esc(u.username)}" onclick="resetPw(${u.id}, this)"><i class="bi bi-key"></i></button>
        ${u.id === ME.user_id ? '' : `<button class="btn btn-sm btn-outline-danger" title="Delete" onclick="delUser(${u.id})"><i class="bi bi-trash"></i></button>`}
      </td></tr>`).join('');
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

async function refreshAll() {
  await Promise.all([loadStats(), loadRepos(), loadJobs(), loadBackups(), loadLogs()]);
}

$('#repoForm').addEventListener('submit', async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await api('/api/repos', 'POST', f);
  if (r.ok !== false && r.id) { toast('Repository created'); e.target.reset(); $('#repoModal').classList.remove('show'); document.querySelector('.modal-backdrop')?.remove(); loadRepos(); }
  else toast('Create failed: ' + (r.err || r.out || ''), false);
});
$('#jobForm').addEventListener('submit', async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await api('/api/jobs', 'POST', f);
  if (r.ok) { toast('Job added'); e.target.reset(); $('#jobModal').classList.remove('show'); document.querySelector('.modal-backdrop')?.remove(); loadJobs(); }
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
  setInterval(loadBackups, 5000);
  setInterval(loadStats, 10000);
})();
