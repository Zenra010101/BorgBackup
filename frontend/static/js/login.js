const $ = s => document.querySelector(s);
$('#loginForm').addEventListener('submit', async e => {
  e.preventDefault();
  const f = Object.fromEntries(new FormData(e.target));
  const r = await fetch('/api/login', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(f),
  });
  const data = await r.json();
  if (data.ok) {
    window.location.href = '/';
  } else {
    $('#loginError').textContent = data.error || 'Login failed';
    $('#loginError').style.display = 'block';
  }
});
