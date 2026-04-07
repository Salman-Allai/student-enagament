// augment.js repurposed as script.js (safe replacement option)
// Non-destructive behaviours: teacher register as host, start/stop, chat optimistic UI, pre-recorded listing.
// NOTE: Back up your original script.js before overwriting.

(function () {
  const socket = io();
  const urlParams = new URLSearchParams(window.location.search);
  let mode = (urlParams.get('mode') || 'student').toLowerCase();
  if (mode === 'teacher') mode = 'host';
  const providedName = urlParams.get('name') || `User-${Math.floor(Math.random()*9000)+1000}`;

  // DOM helpers
  function $id(id) { return document.getElementById(id); }
  function appendMessage(text, cls='system') {
    const chatMessages = $id('chatMessages');
    if (!chatMessages) return;
    const el = document.createElement('div');
    el.className = 'msg ' + cls;
    el.textContent = text;
    chatMessages.appendChild(el);
    chatMessages.scrollTop = chatMessages.scrollHeight;
  }
  function show(el) { if (el) el.style.display = 'flex'; }
  function hide(el) { if (el) el.style.display = 'none'; }

  // Elements
  const loginModal = $id('loginModal');
  const doLogin = $id('doLogin');
  const cancelLogin = $id('cancelLogin');
  const teacherPass = $id('teacherPass');
  const hostArea = $id('hostArea');
  const startClassBtn = $id('startClassBtn');
  const stopClassBtn = $id('stopClassBtn');
  const preRecordedBtn = $id('preRecordedBtn');
  const sendBtn = $id('sendBtn');
  const chatInput = $id('chatInput');
  const chatTarget = $id('chatTarget');
  const chatMessages = $id('chatMessages');

  // Local state
  let clientSid = null;
  let isTeacher = false;

  // Register as student initially; teacher re-registers after login
  socket.on('connect', () => {
    clientSid = socket.id;
    socket.emit('register', { role: 'student', name: providedName });
    appendMessage('System: connected (registered as student)', 'system');
  });

  socket.on('register_ack', (d) => {
    if (d && d.sid) clientSid = d.sid;
    appendMessage('System: register_ack received', 'system');
  });

  // Class state handling
  socket.on('class_state', (state) => {
    if (mode === 'student') {
      const el = $id('engagementLabel');
      if (el) el.textContent = state.active ? 'Class active — camera will be requested' : 'Waiting for teacher to start class';
    } else {
      if (startClassBtn) startClassBtn.disabled = state.active;
      if (stopClassBtn) stopClassBtn.disabled = !state.active;
    }
  });
  socket.on('class_started', () => appendMessage('System: Class started', 'system'));
  socket.on('class_stopped', () => appendMessage('System: Class stopped', 'system'));
  socket.on('start_failed', (d) => appendMessage('System: start failed — ' + (d && d.reason ? d.reason : 'permission'), 'system'));
  socket.on('stop_failed', (d) => appendMessage('System: stop failed — ' + (d && d.reason ? d.reason : 'permission'), 'system'));

  // processed frames -> preview
  socket.on('processed', (d) => {
    const img = $id('processedFrame');
    if (img) img.src = d;
  });

  // Chat incoming
  socket.on('chat_message', (m) => {
    const who = m.name || m.sid;
    const t = new Date((m.time || Date.now()) * 1000).toLocaleTimeString();
    const isPrivate = m.target && m.target !== 'all';
    const label = isPrivate ? `${who} (private)` : who;
    appendMessage(`[${t}] ${label}: ${m.text}`, isPrivate ? 'private' : 'chat');
  });

  // Wire login button (safe: will not remove other handlers)
  if (doLogin && !doLogin.__augmentHooked) {
    doLogin.__augmentHooked = true;
    doLogin.addEventListener('click', async () => {
      const pass = teacherPass && teacherPass.value ? teacherPass.value.trim() : '';
      if (!pass) {
        appendMessage('System: enter password', 'system');
        return;
      }
      try {
        const r = await fetch('/login', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ password: pass }) });
        if (r.ok) {
          const js = await r.json();
          if (js.ok) {
            isTeacher = true;
            socket.emit('register', { role: 'host', name: providedName });
            appendMessage('System: Logged in as teacher', 'system');
            if (hostArea) hostArea.style.display = 'block';
            if (loginModal) loginModal.style.display = 'none';
            return;
          }
        }
        appendMessage('System: invalid teacher password', 'system');
      } catch (e) {
        appendMessage('System: login error', 'system');
        console.warn('login error', e);
      }
    });
  }

  // Start / Stop class buttons
  if (startClassBtn && !startClassBtn.__augmentHooked) {
    startClassBtn.__augmentHooked = true;
    startClassBtn.addEventListener('click', () => {
      if (!isTeacher) { appendMessage('System: you must log in as teacher to start', 'system'); return; }
      socket.emit('start_class');
    });
  }
  if (stopClassBtn && !stopClassBtn.__augmentHooked) {
    stopClassBtn.__augmentHooked = true;
    stopClassBtn.addEventListener('click', () => {
      if (!isTeacher) { appendMessage('System: you must log in as teacher to stop', 'system'); return; }
      socket.emit('stop_class');
    });
  }

  // Chat send (optimistic UI)
  if (sendBtn && !sendBtn.__augmentHooked) {
    sendBtn.__augmentHooked = true;
    sendBtn.addEventListener('click', () => {
      const text = chatInput && chatInput.value ? chatInput.value.trim() : '';
      if (!text) return;
      const target = chatTarget && chatTarget.value ? chatTarget.value : 'all';
      const t = new Date().toLocaleTimeString();
      const targetLabel = (target && target !== 'all') ? `-> ${target}` : '';
      appendMessage(`[${t}] You ${targetLabel}: ${text}`, 'you');
      socket.emit('chat_message', { text, name: providedName, target: target || 'all' });
      if (chatInput) chatInput.value = '';
    });
    // Enter key
    if (chatInput && !chatInput.__augmentEnterHooked) {
      chatInput.__augmentEnterHooked = true;
      chatInput.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); sendBtn.click(); } });
    }
  }

  // Pre-recorded button
  if (preRecordedBtn && !preRecordedBtn.__augmentHooked) {
    preRecordedBtn.__augmentHooked = true;
    preRecordedBtn.addEventListener('click', async () => {
      try {
        const r = await fetch('/pre_recorded');
        if (!r.ok) { appendMessage('System: failed to fetch recordings', 'system'); return; }
        const recs = await r.json();
        let html = '<h2 style="color:#fff">Recordings</h2>';
        if (!recs || recs.length === 0) html += '<p style="color:#fff">No recordings yet.</p>';
        else {
          html += '<ul style="color:#fff">';
          recs.forEach(it => { html += `<li><a style="color:#8fd3ff" href="/recording/${it.filepath}" target="_blank">${it.class_id} — ${it.student_sid}</a></li>`; });
          html += '</ul>';
        }
        const win = window.open('', '_blank', 'noopener');
        if (win) { win.document.body.style.background = '#08162b'; win.document.body.style.color = '#fff'; win.document.body.innerHTML = html; }
      } catch (e) {
        appendMessage('System: error loading recordings', 'system');
      }
    });
  }

  // Safe student card updater (if host UI exists)
  socket.on('students_snapshot', (snap) => {
    const studentsList = $id('studentsList');
    const chatTarget = $id('chatTarget');
    if (!studentsList) return;
    studentsList.innerHTML = '';
    if (chatTarget) { chatTarget.innerHTML = '<option value="all">Everyone</option>'; }
    try {
      snap.forEach(s => {
        const sid = s.student_id;
        let card = document.getElementById('student-' + sid);
        if (!card) {
          card = document.createElement('div');
          card.id = 'student-' + sid;
          card.className = 'student-card';
          card.innerHTML = `<img src="${s.frame || ''}" alt="thumb"><div style="flex:1"><div class="student-name">${s.name || sid}</div><div class="student-status">${s.status || 'Maybe'}</div><div style="margin-top:8px"><button data-sid="${sid}" class="small-btn send-request">Request Mic</button> <button data-sid="${sid}" class="small-btn allow-mic">Allow Mic</button> <button data-sid="${sid}" class="small-btn revoke-mic">Revoke Mic</button></div></div>`;
          studentsList.prepend(card);
          // add to chat recipients
          if (chatTarget) {
            const opt = document.createElement('option');
            opt.value = sid; opt.textContent = s.name || sid;
            chatTarget.appendChild(opt);
          }
          // wire buttons
          card.querySelector('.send-request').addEventListener('click', (e) => { const t = e.currentTarget.getAttribute('data-sid'); socket.emit('request_mic', { target: t }); appendMessage(`System: mic requested for ${t}`, 'system'); });
          card.querySelector('.allow-mic').addEventListener('click', (e) => { const t = e.currentTarget.getAttribute('data-sid'); socket.emit('allow_mic', { target: t }); appendMessage(`System: mic allowed for ${t}`, 'system'); });
          card.querySelector('.revoke-mic').addEventListener('click', (e) => { const t = e.currentTarget.getAttribute('data-sid'); socket.emit('revoke_mic', { target: t }); appendMessage(`System: mic revoked for ${t}`, 'system'); });
        } else {
          const img = card.querySelector('img'); if (s.frame) img.src = s.frame;
          const st = card.querySelector('.student-status'); st.textContent = s.status || 'Maybe';
        }
      });
    } catch (e) { console.warn('students_snapshot handler error', e); }
  });

  // Expose debug helpers
  window.__augment = { appendMessage, socket };
})();