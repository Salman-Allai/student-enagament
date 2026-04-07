import os
import time
import base64
import uuid
import sqlite3
from typing import Optional
from flask import Flask, send_file, abort, request, jsonify
from flask_socketio import SocketIO, emit
# Optional heavy deps guarded - app will still run without FER
try:
    import cv2
    import numpy as np
except Exception:
    cv2 = None
    np = None

# Optional emotion detector (FER). If not installed, emotion features are disabled.
try:
    from fer import FER
    FER_AVAILABLE = True
except Exception:
    FER_AVAILABLE = False

# Configuration
HOST = "0.0.0.0"
PORT = int(os.environ.get("PORT", 5000))
DATA_DIR = os.path.join(os.getcwd(), "data")
RECORDINGS_DIR = os.path.join(DATA_DIR, "recordings")
DB_PATH = os.path.join(DATA_DIR, "meta.db")
TEACHER_PASSWORD = os.environ.get("TEACHER_PASS", "teacherpass")

os.makedirs(RECORDINGS_DIR, exist_ok=True)
os.makedirs(DATA_DIR, exist_ok=True)

app = Flask(__name__, static_folder='.')
socketio = SocketIO(app, cors_allowed_origins="*", logger=False, engineio_logger=False)

# Runtime state
students = {}    # sid -> { name, last_seen, status, last_frame_b64, ip, current_writer, mic_ready }
teachers = set()  # set of sids
muted_by_teacher = set()
class_state = {'active': False, 'started_by': None, 'started_at': None, 'id': None}

# Face cascade if OpenCV present
face_cascade = None
if cv2 is not None:
    try:
        face_cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")
    except Exception:
        face_cascade = None

# FER detector (optional)
detector = None
if FER_AVAILABLE and cv2 is not None:
    try:
        detector = FER(mtcnn=True)
        print("FER loaded")
    except Exception as e:
        print("FER init failed:", e)
        detector = None


# ---------------------------
# Database helpers
# ---------------------------
def init_db():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS classes (
                      id TEXT PRIMARY KEY,
                      started_at REAL,
                      stopped_at REAL
                   )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS recordings (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      class_id TEXT,
                      student_sid TEXT,
                      filepath TEXT
                   )""")
    cur.execute("""CREATE TABLE IF NOT EXISTS emotions (
                      id INTEGER PRIMARY KEY AUTOINCREMENT,
                      class_id TEXT,
                      student_sid TEXT,
                      ts REAL,
                      label TEXT,
                      score REAL
                   )""")
    conn.commit()
    conn.close()


def db_add_class(cid: str, started_at: float):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("INSERT OR IGNORE INTO classes (id, started_at, stopped_at) VALUES (?, ?, ?)", (cid, started_at, None))
    conn.commit()
    conn.close()


def db_end_class(cid: str, stopped_at: float):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("UPDATE classes SET stopped_at = ? WHERE id = ?", (stopped_at, cid))
    conn.commit()
    conn.close()


def db_add_recording(class_id: str, student_sid: str, filepath: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("INSERT INTO recordings (class_id, student_sid, filepath) VALUES (?, ?, ?)", (class_id, student_sid, filepath))
    conn.commit()
    conn.close()


def db_add_emotion(class_id: str, student_sid: str, ts: float, label: str, score: float):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("INSERT INTO emotions (class_id, student_sid, ts, label, score) VALUES (?, ?, ?, ?, ?)",
                (class_id, student_sid, ts, label, float(score)))
    conn.commit()
    conn.close()


def db_get_emotions(class_id: str, student_sid: str):
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT ts, label, score FROM emotions WHERE class_id = ? AND student_sid = ? ORDER BY ts ASC", (class_id, student_sid))
    rows = cur.fetchall()
    conn.close()
    return [{"time": r[0], "label": r[1], "score": r[2]} for r in rows]


def list_recordings():
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute("SELECT id, class_id, student_sid, filepath FROM recordings ORDER BY id DESC")
    rows = cur.fetchall()
    conn.close()
    out = []
    for r in rows:
        out.append({"id": r[0], "class_id": r[1], "student_sid": r[2], "filepath": r[3]})
    return out


# ---------------------------
# HTTP routes
# ---------------------------
@app.route('/')
def index():
    p = os.path.join(os.getcwd(), 'index.html')
    if os.path.exists(p):
        return send_file(p)
    return "index.html not found", 404


@app.route('/<path:filename>')
def static_files(filename):
    path = os.path.join(os.getcwd(), filename)
    if os.path.exists(path):
        return send_file(path)
    return abort(404)


@app.route('/login', methods=['POST'])
def login_route():
    data = request.json or {}
    if data.get('password') == TEACHER_PASSWORD:
        return jsonify({'ok': True}), 200
    return jsonify({'ok': False}), 403


@app.route('/report/<student_id>')
def report(student_id):
    cid = class_state.get('id')
    if not cid:
        # fallback: last class
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT id FROM classes ORDER BY started_at DESC LIMIT 1")
        row = cur.fetchone()
        conn.close()
        cid = row[0] if row else None
    if not cid:
        return jsonify({'error': 'No class data'}), 404
    emotions = db_get_emotions(cid, student_id)
    return jsonify({'class_id': cid, 'student_id': student_id, 'emotions': emotions}), 200


@app.route('/pre_recorded')
def pre_recorded():
    return jsonify(list_recordings()), 200


@app.route('/recording/<path:filename>')
def serve_recording(filename):
    path = os.path.join(RECORDINGS_DIR, filename)
    if os.path.exists(path):
        return send_file(path)
    return abort(404)


# ---------------------------
# Socket handlers
# ---------------------------
@socketio.on('connect')
def on_connect():
    sid = request.sid
    print(f"[{time.strftime('%H:%M:%S')}] connect {sid}", flush=True)


@socketio.on('disconnect')
def on_disconnect():
    sid = request.sid
    print(f"[{time.strftime('%H:%M:%S')}] disconnect {sid}", flush=True)
    if sid in students:
        students.pop(sid, None)
        socketio.emit('student_disconnect', {'student_id': sid})
    if sid in teachers:
        teachers.discard(sid)
    if sid in muted_by_teacher:
        muted_by_teacher.discard(sid)


@socketio.on('register')
def on_register(data):
    sid = request.sid
    role = data.get('role', 'student')
    name = data.get('name') or (f'student-{sid[:6]}' if role == 'student' else f'teacher-{sid[:6]}')
    ip = request.remote_addr
    if role in ('host', 'teacher'):
        teachers.add(sid)
        snapshot = []
        for st_sid, st in students.items():
            snapshot.append({
                'student_id': st_sid,
                'name': st.get('name'),
                'status': st.get('status'),
                'frame': st.get('last_frame_b64'),
                'ip': st.get('ip'),
                'mic_ready': st.get('mic_ready', False),
                'muted': st_sid in muted_by_teacher
            })
        emit('register_ack', {'sid': sid, 'role': 'teacher', 'ip': ip})
        emit('students_snapshot', snapshot)
        emit('class_state', class_state)
        print(f"registered teacher {sid} ip={ip}", flush=True)
    else:
        students[sid] = {'name': name, 'last_seen': time.time(), 'status': 'Maybe', 'last_frame_b64': None, 'ip': ip, 'current_writer': None, 'mic_ready': False}
        emit('register_ack', {'sid': sid, 'role': 'student', 'ip': ip})
        emit('class_state', class_state)
        socketio.emit('student_connect', {'student_id': sid, 'name': name, 'status': 'Maybe', 'ip': ip, 'mic_ready': False, 'muted': sid in muted_by_teacher})
        print(f"registered student {name} -> {sid} ip={ip}", flush=True)


@socketio.on('start_class')
def on_start_class():
    sid = request.sid
    if sid not in teachers:
        emit('start_failed', {'reason': 'Only teacher can start'})
        return
    cid = str(uuid.uuid4())
    class_state['active'] = True
    class_state['started_by'] = sid
    class_state['started_at'] = time.time()
    class_state['id'] = cid
    db_add_class(cid, class_state['started_at'])
    socketio.emit('class_started', class_state)
    socketio.emit('class_state', class_state)
    print(f"class started {cid}", flush=True)


@socketio.on('stop_class')
def on_stop_class():
    sid = request.sid
    if sid not in teachers:
        emit('stop_failed', {'reason': 'Only teacher can stop'})
        return
    class_state['active'] = False
    stopped_at = time.time()
    db_end_class(class_state.get('id'), stopped_at)
    # close writers
    for s_sid, s in list(students.items()):
        writer_info = s.get('current_writer')
        if writer_info:
            try:
                writer_info['writer'].release()
            except Exception:
                pass
            s['current_writer'] = None
    socketio.emit('class_stopped', {'stopped_by': sid, 'stopped_at': stopped_at})
    socketio.emit('class_state', class_state)
    print(f"class stopped {class_state.get('id')}", flush=True)
    class_state['id'] = None
    class_state['started_by'] = None
    class_state['started_at'] = None


@socketio.on('frame')
def on_frame(data):
    sid = request.sid
    if not class_state['active']:
        return
    if sid not in students:
        return
    if cv2 is None or np is None:
        # If OpenCV missing, just echo frame back (no processing)
        emit('processed', data)
        return
    # decode
    try:
        header, encoded = data.split(',', 1)
        frame_bytes = base64.b64decode(encoded)
        arr = np.frombuffer(frame_bytes, np.uint8)
        frame = cv2.imdecode(arr, cv2.IMREAD_COLOR)
    except Exception as e:
        print("frame decode error", e, flush=True)
        return

    now = time.time()
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    faces = []
    if face_cascade is not None:
        faces = face_cascade.detectMultiScale(gray, 1.1, 5, minSize=(60, 60))

    if len(faces) > 0:
        students[sid]['status'] = 'Engaged'
        students[sid]['last_seen'] = now
    else:
        if now - students[sid].get('last_seen', now) > 3:
            students[sid]['status'] = 'Not Engaged'
        else:
            students[sid]['status'] = 'Maybe'

    # Emotion detection (optional)
    if detector is not None and len(faces) > 0:
        try:
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            results = detector.detect_emotions(rgb)
            for res in results:
                if 'emotions' in res and res['emotions']:
                    emo = res['emotions']
                    top_label = max(emo.items(), key=lambda kv: kv[1])[0]
                    score = emo[top_label]
                    db_add_emotion(class_state.get('id'), sid, now, top_label, score)
        except Exception as e:
            print("emotion detect error", e, flush=True)

    # annotate
    for (x, y, w, h) in faces:
        cv2.rectangle(frame, (x, y), (x + w, y + h), (0, 255, 0), 2)
    color = (0, 255, 0) if students[sid]['status'] == 'Engaged' else (0, 0, 255)
    cv2.putText(frame, f"Engagement: {students[sid]['status']}", (20, 40), cv2.FONT_HERSHEY_SIMPLEX, 1, color, 2)

    _, jpeg = cv2.imencode('.jpg', frame, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    b64_full = base64.b64encode(jpeg.tobytes()).decode('utf-8')
    data_url_full = f"data:image/jpeg;base64,{b64_full}"
    emit('processed', data_url_full)

    # update teacher thumbnails
    payload = {'student_id': sid, 'name': students[sid]['name'], 'status': students[sid]['status'], 'frame': data_url_full, 'ip': students[sid]['ip'], 'muted': sid in muted_by_teacher, 'mic_ready': students[sid].get('mic_ready', False)}
    if teachers:
        socketio.emit('student_update', payload, to=list(teachers))

    # recording to per-student file if class active
    cid = class_state.get('id')
    if cid:
        rec_dir = os.path.join(RECORDINGS_DIR, cid)
        os.makedirs(rec_dir, exist_ok=True)
        writer_info = students[sid].get('current_writer')
        if writer_info is None:
            fname = f"{sid}.mp4"
            fpath = os.path.join(rec_dir, fname)
            height, width = frame.shape[:2]
            try:
                fourcc = cv2.VideoWriter_fourcc(*'mp4v')
                writer = cv2.VideoWriter(fpath, fourcc, 10.0, (width, height))
                students[sid]['current_writer'] = {'writer': writer, 'path': f"{cid}/{fname}"}
                db_add_recording(cid, sid, students[sid]['current_writer']['path'])
            except Exception as e:
                print("video writer create error", e, flush=True)
                students[sid]['current_writer'] = None
        try:
            if students[sid]['current_writer']:
                students[sid]['current_writer']['writer'].write(frame)
        except Exception as e:
            print("write frame error", e, flush=True)


# Chat - group + private
@socketio.on('chat_message')
def on_chat_message(data):
    text = (data.get('text') or '').strip()
    name = data.get('name') or 'unknown'
    sender = request.sid
    target = data.get('target')  # None / 'all' / sid
    ts = time.time()
    msg = {'text': text, 'name': name, 'sid': sender, 'time': ts}
    if not target or target == 'all':
        socketio.emit('chat_message', {**msg, 'target': 'all'}, broadcast=True)
    else:
        # private to target and sender
        emit('chat_message', {**msg, 'target': target}, to=target)
        emit('chat_message', {**msg, 'target': target}, to=sender)
    print(f"chat from {name} to {target or 'all'}: {text}", flush=True)


# Mic control flow
@socketio.on('mic_ready')
def on_mic_ready(_data):
    sid = request.sid
    if sid in students:
        students[sid]['mic_ready'] = True
        socketio.emit('student_update', {'student_id': sid, 'name': students[sid]['name'], 'status': students[sid]['status'], 'frame': students[sid]['last_frame_b64'], 'ip': students[sid]['ip'], 'mic_ready': True, 'muted': sid in muted_by_teacher}, to=list(teachers))
        print(f"student {sid} mic_ready", flush=True)


@socketio.on('request_mic')
def on_request_mic(data):
    sid = request.sid
    if sid not in teachers:
        emit('request_mic_failed', {'reason': 'only teacher'})
        return
    target = data.get('target')
    if target and target in students:
        emit('mic_requested', {'from': sid}, to=target)
        print(f"teacher {sid} requested mic from {target}", flush=True)


@socketio.on('allow_mic')
def on_allow_mic(data):
    sid = request.sid
    if sid not in teachers:
        emit('allow_mic_failed', {'reason': 'only teacher'})
        return
    target = data.get('target')
    if not target or target not in students:
        emit('allow_mic_failed', {'reason': 'student not found'})
        return
    if target in muted_by_teacher:
        muted_by_teacher.discard(target)
    emit('allow_mic', {'by': sid}, to=target)
    socketio.emit('student_update', {'student_id': target, 'name': students[target]['name'], 'status': students[target]['status'], 'frame': students[target]['last_frame_b64'], 'ip': students[target]['ip'], 'mic_ready': students[target].get('mic_ready', False), 'muted': False}, to=list(teachers))
    print(f"teacher {sid} allowed mic for {target}", flush=True)


@socketio.on('revoke_mic')
def on_revoke_mic(data):
    sid = request.sid
    if sid not in teachers:
        emit('revoke_mic_failed', {'reason': 'only teacher'})
        return
    target = data.get('target')
    if not target or target not in students:
        emit('revoke_mic_failed', {'reason': 'student not found'})
        return
    muted_by_teacher.add(target)
    emit('revoke_mic', {'by': sid}, to=target)
    socketio.emit('student_update', {'student_id': target, 'name': students[target]['name'], 'status': students[target]['status'], 'frame': students[target]['last_frame_b64'], 'ip': students[target]['ip'], 'mic_ready': students[target].get('mic_ready', False), 'muted': True}, to=list(teachers))
    print(f"teacher {sid} revoked mic for {target}", flush=True)


# WebRTC signaling forwarding
@socketio.on('webrtc_offer')
def on_webrtc_offer(data):
    target = data.get('target')
    offer = data.get('offer')
    from_sid = request.sid
    if target:
        emit('webrtc_offer', {'offer': offer, 'from': from_sid}, to=target)
        print(f"webrtc_offer {from_sid} -> {target}", flush=True)


@socketio.on('webrtc_answer')
def on_webrtc_answer(data):
    target = data.get('target')
    answer = data.get('answer')
    from_sid = request.sid
    if target:
        emit('webrtc_answer', {'answer': answer, 'from': from_sid}, to=target)
        print(f"webrtc_answer {from_sid} -> {target}", flush=True)


@socketio.on('webrtc_ice')
def on_webrtc_ice(data):
    target = data.get('target')
    candidate = data.get('candidate')
    from_sid = request.sid
    if target and candidate:
        emit('webrtc_ice', {'candidate': candidate, 'from': from_sid}, to=target)
        # don't spam logs for each candidate


if __name__ == '__main__':
    init_db()
    print("Server starting...", HOST, PORT)
    socketio.run(app, host=HOST, port=PORT, debug=True)
    # PATCH SECTION — merge these handlers into your existing app.py
# 1) If you don't already have /pre_recorded route, add this (paste into your HTTP route section):

@app.route('/pre_recorded')
def pre_recorded():
    # Return list of recordings if you have a DB or recordings folder structure
    # This example reads recorded file entries from an SQLite table 'recordings' if present,
    # otherwise scans the data/recordings directory (class_id/<sid>.mp4).
    try:
        # Try DB first (if you added db helpers)
        conn = sqlite3.connect(DB_PATH)
        cur = conn.cursor()
        cur.execute("SELECT id, class_id, student_sid, filepath FROM recordings ORDER BY id DESC")
        rows = cur.fetchall()
        conn.close()
        out = []
        for r in rows:
            out.append({'id': r[0], 'class_id': r[1], 'student_sid': r[2], 'filepath': r[3]})
        return jsonify(out), 200
    except Exception:
        # Fallback: scan RECORDINGS_DIR
        recs = []
        base = RECORDINGS_DIR
        if os.path.exists(base):
            for cls in os.listdir(base):
                clsdir = os.path.join(base, cls)
                if os.path.isdir(clsdir):
                    for f in os.listdir(clsdir):
                        recs.append({'class_id': cls, 'student_sid': os.path.splitext(f)[0], 'filepath': f"{cls}/{f}"})
        return jsonify(recs), 200

# 2) If you don't already have socket handlers for start/stop classes, add or merge these:

@socketio.on('start_class')
def on_start_class(data=None):
    sid = request.sid
    # if you already track teachers set, keep logic
    if 'teachers' in globals() and sid not in teachers:
        emit('start_failed', {'reason': 'Only teacher can start'})
        return
    # set class_state etc. (if you already have a class_state dict, reuse it)
    class_state['active'] = True
    class_state['started_by'] = sid
    class_state['started_at'] = time.time()
    # set id if not set
    if not class_state.get('id'):
        class_state['id'] = str(uuid.uuid4())
    socketio.emit('class_started', class_state)
    socketio.emit('class_state', class_state)
    print(f"class started by {sid}")

@socketio.on('stop_class')
def on_stop_class(data=None):
    sid = request.sid
    if 'teachers' in globals() and sid not in teachers:
        emit('stop_failed', {'reason': 'Only teacher can stop'})
        return
    class_state['active'] = False
    socketio.emit('class_stopped', {'stopped_by': sid, 'stopped_at': time.time()})
    socketio.emit('class_state', class_state)
    print(f"class stopped by {sid}")

# 3) Chat handler (group + private); merge with your existing chat if present:
@socketio.on('chat_message')
def on_chat_message(data):
    # Expected payload from client:
    # { text: string, name: string, target: "all" or <sid> }
    text = (data.get('text') or '').strip()
    name = data.get('name') or 'unknown'
    sender = request.sid
    target = data.get('target')  # 'all' or sid
    ts = time.time()
    msg = {'text': text, 'name': name, 'sid': sender, 'time': ts}
    if not target or target == 'all':
        socketio.emit('chat_message', {**msg, 'target': 'all'}, broadcast=True)
    else:
        # private: send to both recipient and sender
        emit('chat_message', {**msg, 'target': target}, to=target)
        emit('chat_message', {**msg, 'target': target}, to=sender)
    print(f"chat from {name} to {target or 'all'}: {text}")
# END PATCH SECTION