// ---- verification dashboard ------------------------------------------------

const VSTATUS_COLOR = {
  VERIFIED: 'success', INCONSISTENT: 'danger', PENDING: 'secondary',
  CURRENT: 'success', OUTDATED: 'warning', MISSING: 'danger',
  INCOMPLETE: 'warning', UNKNOWN: 'secondary',
  SUCCESS: 'success', RESTORED: 'info', FAILED: 'danger', UNTESTED: 'secondary',
};

function vBadge(s) {
  return `<span class="badge text-bg-${VSTATUS_COLOR[s] || 'secondary'}">${esc(s)}</span>`;
}

function fmtSeconds(s) {
  if (s == null) return '—';
  if (s < 60) return s.toFixed(1) + 's';
  if (s < 3600) return (s / 60).toFixed(1) + 'm';
  return (s / 3600).toFixed(2) + 'h';
}

async function loadVerification() {
  const data = await api('/api/verification/dashboard');
  if (!Array.isArray(data)) return;

  const verified = data.filter(r => r.integrity_status === 'VERIFIED').length;
  const issues = data.filter(r =>
    r.integrity_status === 'INCONSISTENT' ||
    ['OUTDATED', 'MISSING', 'INCOMPLETE'].includes(r.age_status) ||
    r.restore_status === 'FAILED'
  ).length;
  const rtoVals = data.filter(r => r.rto_seconds != null).map(r => r.rto_seconds);
  const avgRTO = rtoVals.length ? rtoVals.reduce((a, b) => a + b, 0) / rtoVals.length : null;
  const restoreTested = data.filter(r => r.restore_status !== 'UNTESTED').length;

  $('#vVerified').textContent = `${verified} / ${data.length}`;
  $('#vIssues').textContent = issues;
  $('#vAvgRTO').textContent = avgRTO != null ? fmtSeconds(avgRTO) : '—';
  $('#vRestoreTested').textContent = `${restoreTested} / ${data.length}`;

  renderPagedTable('verificationRows', data, r => `
    <tr>
      <td class="mono small">${esc(r.archive)}</td>
      <td>${esc(r.job_name)}</td>
      <td>${vBadge(r.integrity_status)}
          ${r.v_checked != null
            ? ` <span class="text-secondary small">${r.v_matched}/${r.v_checked}</span>`
            : ''}</td>
      <td>${vBadge(r.age_status)}
          ${r.age_days != null
            ? ` <span class="text-secondary small">${r.age_days}d</span>`
            : ''}</td>
      <td>${vBadge(r.restore_status)}
          ${r.rt_checked != null
            ? ` <span class="text-secondary small">${r.rt_matched}/${r.rt_checked}</span>`
            : ''}</td>
      <td class="small">${fmtSeconds(r.rto_seconds)}</td>
      <td class="small">${fmtSeconds(r.rpo_seconds)}</td>
      <td class="small">${fmtDT(r.verified_at || r.restore_at || r.started_at)}</td>
      <td class="text-nowrap">
        ${can('staff') ? `
          <button class="btn btn-sm btn-outline-warning" title="Verify SHA-256"
            onclick="verifyAndRefreshVDash(${r.id})"><i class="bi bi-hash"></i></button>
          <button class="btn btn-sm btn-outline-primary" title="Run Isolated Restore Test"
            onclick="runRestoreTest(${r.id})"><i class="bi bi-play-circle"></i></button>
        ` : '<span class="text-secondary small">—</span>'}
      </td>
    </tr>`, '<tr><td colspan="9" class="text-center text-secondary">No backups</td></tr>');

  loadAuditLogs();
}

async function loadAuditLogs() {
  const logs = await api('/api/verification/audit-logs');
  if (!Array.isArray(logs)) {
    renderPagedTable('auditRows', [], () => '', '<tr><td colspan="5" class="text-center text-secondary">No access</td></tr>');
    return;
  }
  renderPagedTable('auditRows', logs, a => `
    <tr>
      <td class="mono small">${esc(a.archive || (a.backup_id ? '#' + a.backup_id : '—'))}</td>
      <td>${vBadge(a.status)}</td>
      <td><span class="badge border text-secondary">${esc(a.category)}</span></td>
      <td class="small text-secondary">${esc(a.details || '—')}</td>
      <td class="small">${fmtDT(a.checked_at)}</td>
    </tr>`, '<tr><td colspan="5" class="text-center text-secondary">No audit entries yet</td></tr>');
}

async function verifyAndRefreshVDash(id) {
  const r = await api(`/api/backups/${id}/verify`, 'POST');
  toast(r.ok ? 'SHA-256 manifest matches — backup verified'
    : `Mismatch (${r.diffs ? r.diffs.length : 0} diffs)`, r.ok);
  loadVerification();
  loadBackups();
}

async function runRestoreTest(backupId) {
  if (!confirm('Run an isolated restore test for this backup?\nThis may take a while.')) return;
  toast('Restore test running…');
  const r = await api('/api/restore-tests', 'POST', { backup_id: backupId });
  if (r.ok) {
    toast(`Restore complete — RTO: ${fmtSeconds(r.rto_seconds)} | ` +
      (r.verified ? `${r.matched}/${r.checked} files verified` : 'no manifest to verify'));
  }
  loadVerification();
}

document.querySelectorAll('button.nav-link').forEach(btn => {
  if (btn.getAttribute('href') === '#tabVerification') {
    btn.addEventListener('shown.bs.tab', () => loadVerification());
  }
});
