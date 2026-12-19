from flask import Flask, render_template, request, redirect, session, jsonify
from flask_socketio import SocketIO, emit, join_room
import sqlite3, datetime, math, random, time as _time, os, requests
from werkzeug.utils import secure_filename
from model import predict_risk, health_score, generate_tips
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'dev-fallback-key-change-me')
socketio = SocketIO(app, cors_allowed_origins="*", async_mode='eventlet')
DB = 'health.db'

UPLOAD_FOLDER = 'static/uploads'
ALLOWED_EXT = {'png','jpg','jpeg','gif','webp','pdf'}
os.makedirs(UPLOAD_FOLDER, exist_ok=True)
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER
app.config['MAX_CONTENT_LENGTH'] = 8 * 1024 * 1024  # 8MB

ANTHROPIC_API_KEY = os.environ.get('ANTHROPIC_API_KEY', '')

# ── DB INIT ──────────────────────────────────────────────────────────────────
def init_db():
    with sqlite3.connect(DB) as con:
        c = con.cursor()

        # ── UNIFIED USERS TABLE (phone-based login) ──────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT UNIQUE NOT NULL,
            password TEXT NOT NULL,
            name TEXT,
            role TEXT DEFAULT 'patient',
            specialty TEXT,
            location TEXT,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')
        # Migrate old users table (pre-existing schema without phone/role columns)
        for col, ddl in [('phone','TEXT'),('name','TEXT'),('role',"TEXT DEFAULT 'patient'"),
                          ('specialty','TEXT'),('location','TEXT'),
                          ('created_at','DATETIME DEFAULT CURRENT_TIMESTAMP')]:
            try: c.execute(f"ALTER TABLE users ADD COLUMN {col} {ddl}")
            except: pass
        try: c.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_phone ON users(phone)")
        except: pass

        # Add missing columns to existing users table (migration support)
        existing_cols = [col[1] for col in c.execute("PRAGMA table_info(users)").fetchall()]
        for col, typ in [('name', 'TEXT'), ('specialty', 'TEXT'), ('location', 'TEXT'), ('created_at', 'DATETIME')]:
            if col not in existing_cols:
                try:
                    c.execute(f"ALTER TABLE users ADD COLUMN {col} {typ}")
                except:
                    pass

        # ── LEGACY TABLES (keep for backward compatibility) ──────────────────
        # Old patients table (if exists)
        c.execute('''CREATE TABLE IF NOT EXISTS patients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT UNIQUE,
            password TEXT,
            phone TEXT,
            name TEXT
        )''')

        # Old doctors table
        c.execute('''CREATE TABLE IF NOT EXISTS doctors (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT UNIQUE,
            password TEXT,
            specialty TEXT,
            phone TEXT,
            location TEXT
        )''')

        # ── RECORDS ──────────────────────────────────────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS records (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_name TEXT, patient_number TEXT, patient_address TEXT,
            doctor_name TEXT, doctor_id INTEGER, submitted_by TEXT,
            heart_rate REAL, spo2 REAL, temp REAL,
            result TEXT, score INTEGER, tips TEXT,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')
        for col, typ in [('doctor_id','INTEGER'), ('submitted_by','TEXT'),
                         ('tips','TEXT'), ('timestamp','DATETIME DEFAULT CURRENT_TIMESTAMP')]:
            try: c.execute(f"ALTER TABLE records ADD COLUMN {col} {typ}")
            except: pass

        # ── APPOINTMENTS ─────────────────────────────────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS appointments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_name TEXT, doctor_name TEXT, date TEXT, time TEXT,
            status TEXT DEFAULT 'pending'
        )''')
        try: c.execute("ALTER TABLE appointments ADD COLUMN status TEXT DEFAULT 'pending'")
        except: pass

        # ── PRESCRIPTIONS ────────────────────────────────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS prescriptions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            patient_name TEXT, doctor_name TEXT, medication TEXT,
            dosage TEXT, duration TEXT, notes TEXT,
            severity TEXT DEFAULT 'routine',
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')
        try: c.execute("ALTER TABLE prescriptions ADD COLUMN severity TEXT DEFAULT 'routine'")
        except: pass
        try: c.execute("ALTER TABLE prescriptions ADD COLUMN timestamp DATETIME DEFAULT CURRENT_TIMESTAMP")
        except: pass

        # ── MESSAGES ─────────────────────────────────────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            sender TEXT, receiver TEXT, message TEXT,
            attachment TEXT,
            is_read INTEGER DEFAULT 0,
            timestamp DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')
        try: c.execute("ALTER TABLE messages ADD COLUMN attachment TEXT")
        except: pass

        # ── PASSWORD RESET TOKENS ─────────────────────────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS password_resets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            phone TEXT, token TEXT, used INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')

        # ── NOTIFICATIONS ──────────────────────────────────────────────────────
        c.execute('''CREATE TABLE IF NOT EXISTS notifications (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            recipient TEXT, type TEXT, title TEXT, message TEXT,
            link TEXT, is_read INTEGER DEFAULT 0,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP
        )''')

        con.commit()

def get_db():
    return sqlite3.connect(DB)

def notify(con, recipient, ntype, title, message, link=''):
    con.execute(
        "INSERT INTO notifications (recipient,type,title,message,link) VALUES (?,?,?,?,?)",
        (recipient, ntype, title, message, link)
    )

# ── AUTH ROUTES ──────────────────────────────────────────────────────────────

@app.route('/', methods=['GET', 'POST'])
def index():
    if request.method == 'POST':
        return _do_login()
    return render_template('login.html')

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        return _do_login()
    return redirect('/')

def _do_login():
    phone = ''.join(d for d in request.form.get('phone','') if d.isdigit())
    password = request.form.get('password','')

    if not phone or not password:
        return render_template('login.html', error='Phone and password are required.')

    with get_db() as con:
        user = con.execute(
            "SELECT id, phone, password, name, role FROM users WHERE phone=?", (phone,)
        ).fetchone()

        if user:
            pw = user[2] or ''
            ok = check_password_hash(pw, password) if (pw.startswith('pbkdf2:') or pw.startswith('scrypt:')) else pw == password
            if ok:
                session.clear()
                session['user_id'] = user[0]
                session['phone']   = user[1]
                session['name']    = user[3] or phone
                session['role']    = user[4] or 'patient'
                return redirect('/doctor' if session['role'] == 'doctor' else '/patient')

    return render_template('login.html', error='Incorrect phone number or password.')

@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        phone = request.form.get('phone', '').strip()
        password = request.form.get('password', '')
        name = request.form.get('name', '').strip()
        role = request.form.get('role', 'patient')
        specialty = request.form.get('specialty', '') if role == 'doctor' else ''

        # Validation
        if not phone or not password or not name:
            return render_template('register.html', error='All fields required')

        if len(phone) < 10:
            return render_template('register.html', error='Invalid phone number')

        if len(password) < 6:
            return render_template('register.html', error='Password must be 6+ characters')

        try:
            with get_db() as con:
                con.execute(
                    "INSERT INTO users (phone, password, name, role, specialty) VALUES (?,?,?,?,?)",
                    (phone, generate_password_hash(password), name, role, specialty)
                )
                # Auto-login
                session.clear()
                session['phone'] = phone
                session['name'] = name
                session['role'] = role
                return redirect('/doctor' if role == 'doctor' else '/patient')
        except sqlite3.IntegrityError:
            return render_template('register.html', error='Phone number already registered')
        except Exception as e:
            return render_template('register.html', error=f'Registration failed: {str(e)}')

    return render_template('register.html')

@app.route('/logout')
def logout():
    session.clear()
    return redirect('/')

# ── PATIENT ROUTES ───────────────────────────────────────────────────────────

@app.route('/patient')
def patient():
    if 'phone' not in session or session.get('role') != 'patient':
        return redirect('/')

    with get_db() as con:
        # Get doctor list
        doctors = con.execute("SELECT id, name, specialty FROM users WHERE role='doctor'").fetchall()
        # Get appointments
        appointments = con.execute(
            "SELECT * FROM appointments WHERE patient_name=? ORDER BY date, time",
            (session['name'],)
        ).fetchall()
        # Get prescriptions
        prescriptions = con.execute(
            "SELECT * FROM prescriptions WHERE patient_name=? ORDER BY timestamp DESC",
            (session['name'],)
        ).fetchall()
        # Count unread messages
        unread = con.execute(
            "SELECT COUNT(*) FROM messages WHERE receiver=? AND is_read=0",
            (session['name'],)
        ).fetchone()[0]

    return render_template('patient.html',
                         doctors=doctors,
                         appointments=appointments,
                         prescriptions=prescriptions,
                         unread=unread)

@app.route('/predict', methods=['POST'])
def predict():
    if 'phone' not in session:
        return redirect('/')

    f = request.form
    try:
        hr = float(f.get('heart_rate'))
        spo2 = float(f.get('spo2'))
        temp = float(f.get('temp'))
    except:
        return render_template('patient.html', error='Invalid vitals')

    # ── SERVER-SIDE VALIDATION ────────────────────────────────────────────
    errors = []
    if not (20 <= hr <= 250):
        errors.append('Heart rate must be between 20 and 250 bpm.')
    if not (50 <= spo2 <= 100):
        errors.append('SpO₂ must be between 50 and 100%.')
    if not (30 <= temp <= 45):
        errors.append('Temperature must be between 30 and 45°C.')
    if not f.get('patient_name','').strip():
        errors.append('Patient name is required.')
    if errors:
        with get_db() as con:
            doctors = con.execute("SELECT id, name, specialty FROM users WHERE role='doctor'").fetchall()
            appointments = con.execute("SELECT * FROM appointments WHERE patient_name=? ORDER BY date,time",
                                        (session.get('name',''),)).fetchall()
            prescriptions = con.execute("SELECT * FROM prescriptions WHERE patient_name=? ORDER BY timestamp DESC",
                                         (session.get('name',''),)).fetchall()
            unread = con.execute("SELECT COUNT(*) FROM messages WHERE receiver=? AND is_read=0",
                                  (session.get('name',''),)).fetchone()[0]
        return render_template('patient.html', doctors=doctors, appointments=appointments,
                               prescriptions=prescriptions, unread=unread, error=' '.join(errors))

    # Predict risk
    risk = predict_risk(hr, spo2, temp)
    score = health_score(hr, spo2, temp)
    tips = generate_tips(hr, spo2, temp)

    # Resolve doctor name from selected doctor id
    doctor_id = f.get('doctor_id')
    doctor_name = 'Unassigned'
    with get_db() as con:
        if doctor_id:
            row = con.execute("SELECT name FROM users WHERE id=? AND role='doctor'", (doctor_id,)).fetchone()
            if row: doctor_name = row[0]
        con.execute(
            '''INSERT INTO records
               (patient_name, patient_number, patient_address, doctor_name, doctor_id,
                heart_rate, spo2, temp, result, score, tips, submitted_by)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)''',
            (f.get('patient_name'), f.get('patient_number'), f.get('patient_address'),
             doctor_name, doctor_id, hr, spo2, temp, risk, score, '|'.join(tips), session['name'])
        )

    data = {
        'patient_name': f.get('patient_name'),
        'patient_number': f.get('patient_number'),
        'patient_address': f.get('patient_address'),
        'heart_rate': hr, 'spo2': spo2, 'temp': temp
    }
    return render_template('dashboard.html',
                         data=data, doctor_name=doctor_name,
                         hr=hr, spo2=spo2, temp=temp,
                         result=risk, score=score, tips=tips)

# ── DOCTOR ROUTES ────────────────────────────────────────────────────────────

@app.route('/doctor')
def doctor():
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')

    with get_db() as con:
        data = con.execute(
            '''SELECT id, patient_name, patient_number, patient_address,
                      doctor_name, COALESCE(doctor_id,0), COALESCE(submitted_by,''),
                      heart_rate, spo2, temp, result, COALESCE(score,0)
               FROM records ORDER BY id DESC'''
        ).fetchall()
        patients = con.execute(
            "SELECT DISTINCT patient_name FROM records"
        ).fetchall()
        appointments = con.execute(
            "SELECT * FROM appointments WHERE doctor_name=? ORDER BY date, time",
            (session['name'],)
        ).fetchall()
        prescriptions = con.execute(
            "SELECT * FROM prescriptions WHERE doctor_name=? ORDER BY timestamp DESC",
            (session['name'],)
        ).fetchall()
        unread = con.execute(
            "SELECT COUNT(*) FROM messages WHERE receiver=? AND is_read=0",
            (session['name'],)
        ).fetchone()[0]

    return render_template('doctor.html', data=data, patients=patients,
                          appointments=appointments, prescriptions=prescriptions,
                          unread=unread)

@app.route('/appointment-action', methods=['GET', 'POST'])
def appointment_action():
    if request.method == 'GET':
        return redirect('/doctor')
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')
    appt_id = request.form.get('id')
    action = request.form.get('action')
    if action in ('accepted','rejected'):
        with get_db() as con:
            con.execute("UPDATE appointments SET status=? WHERE id=?", (action, appt_id))
            row = con.execute("SELECT patient_name, doctor_name, date, time FROM appointments WHERE id=?", (appt_id,)).fetchone()
            if row:
                icon = '✅' if action=='accepted' else '❌'
                notify(con, row[0], 'appointment', f'{icon} Appointment {action.title()}',
                       f'Dr. {row[1]} {action} your appointment on {row[2]} at {row[3]}.', '/appointments')
    return redirect('/doctor')

@app.route('/accept-appointment/<int:appt_id>', methods=['POST'])
def accept_appointment(appt_id):
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')

    with get_db() as con:
        con.execute("UPDATE appointments SET status='accepted' WHERE id=?", (appt_id,))

    return redirect('/doctor')

@app.route('/reject-appointment/<int:appt_id>', methods=['POST'])
def reject_appointment(appt_id):
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')

    with get_db() as con:
        con.execute("UPDATE appointments SET status='rejected' WHERE id=?", (appt_id,))

    return redirect('/doctor')

@app.route('/prescribe', methods=['POST'])
def prescribe():
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')

    f = request.form
    with get_db() as con:
        con.execute(
            '''INSERT INTO prescriptions
               (patient_name, doctor_name, medication, dosage, duration, notes, severity)
               VALUES (?,?,?,?,?,?,?)''',
            (f.get('patient_name'), session['name'],
             f.get('medication'), f.get('dosage'),
             f.get('duration'), f.get('notes'), f.get('severity', 'routine'))
        )
        notify(con, f.get('patient_name'), 'prescription', '💊 New Prescription',
               f"Dr. {session['name']} prescribed {f.get('medication')}.", '/patient')
    return redirect('/doctor')

# ── SHARED ROUTES ────────────────────────────────────────────────────────────

@app.route('/appointments')
def appointments():
    if 'phone' not in session:
        return redirect('/')

    with get_db() as con:
        if session.get('role') == 'doctor':
            data = con.execute(
                "SELECT * FROM appointments WHERE doctor_name=? ORDER BY date, time",
                (session['name'],)
            ).fetchall()
        else:
            data = con.execute(
                "SELECT * FROM appointments WHERE patient_name=? ORDER BY date, time",
                (session['name'],)
            ).fetchall()

    return render_template('appointments.html', data=data)

@app.route('/book', methods=['POST'])
def book():
    if 'phone' not in session:
        return redirect('/')
    f = request.form
    with get_db() as con:
        con.execute(
            "INSERT INTO appointments (patient_name, doctor_name, date, time, status) VALUES (?,?,?,?,?)",
            (f.get('patient_name'), f.get('doctor_name'),
             f.get('date'), f.get('time'), 'pending')
        )
        notify(con, f.get('doctor_name'), 'appointment', '📅 New Appointment Request',
               f"{f.get('patient_name')} requested an appointment on {f.get('date')} at {f.get('time')}.", '/appointments')
    return redirect('/patient')

@app.route('/history')
def history():
    if 'phone' not in session:
        return redirect('/')
    with get_db() as con:
        if session.get('role') == 'doctor':
            data = con.execute(
                '''SELECT id, patient_name, patient_number, patient_address,
                          doctor_name, COALESCE(doctor_id,0), COALESCE(submitted_by,''),
                          heart_rate, spo2, temp, result, COALESCE(score,0)
                   FROM records ORDER BY id DESC'''
            ).fetchall()
        else:
            data = con.execute(
                '''SELECT id, patient_name, patient_number, patient_address,
                          doctor_name, COALESCE(doctor_id,0), COALESCE(submitted_by,''),
                          heart_rate, spo2, temp, result, COALESCE(score,0)
                   FROM records
                   WHERE submitted_by=? OR patient_name=?
                   ORDER BY id DESC''',
                (session['name'], session['name'])
            ).fetchall()
    return render_template('history.html', data=data)

@app.route('/analytics')
def analytics():
    if 'phone' not in session:
        return redirect('/')
    with get_db() as con:
        rows = con.execute(
            "SELECT heart_rate, spo2, temp, COALESCE(score,0) FROM records"
        ).fetchall()
    hr    = [r[0] for r in rows]
    spo2  = [r[1] for r in rows]
    temp  = [r[2] for r in rows]
    score = [r[3] for r in rows]
    return render_template('analytics.html', hr=hr, spo2=spo2, temp=temp, score=score)

@app.route('/emergency-guide')
def emergency_guide():
    return render_template('emergency_guide.html')

@app.route('/chat-page')
def chat_page():
    if 'phone' not in session:
        return redirect('/')
    with get_db() as con:
        if session.get('role') == 'doctor':
            rows = con.execute(
                "SELECT DISTINCT patient_name FROM records"
            ).fetchall()
            contacts = [r[0] for r in rows]
        else:
            rows = con.execute("SELECT name FROM users WHERE role='doctor'").fetchall()
            contacts = [r[0] for r in rows]
        con.execute("UPDATE messages SET is_read=1 WHERE receiver=?",
                    (session['name'],))
    return render_template('chat.html', contacts=contacts)

@app.route('/chat/contacts')
def chat_contacts():
    if 'phone' not in session:
        return jsonify([])
    with get_db() as con:
        if session.get('role') == 'doctor':
            rows = con.execute("SELECT DISTINCT patient_name FROM records").fetchall()
            names = [r[0] for r in rows]
        else:
            rows = con.execute("SELECT name FROM users WHERE role='doctor'").fetchall()
            names = [r[0] for r in rows]
    return jsonify(names)

@app.route('/chat/messages/<other>')
def chat_messages(other):
    if 'phone' not in session:
        return jsonify([])
    me = session['name']
    with get_db() as con:
        msgs = con.execute(
            '''SELECT sender, receiver, message, timestamp, COALESCE(attachment,'') FROM messages
               WHERE (sender=? AND receiver=?) OR (sender=? AND receiver=?)
               ORDER BY timestamp ASC LIMIT 100''',
            (me, other, other, me)
        ).fetchall()
        con.execute("UPDATE messages SET is_read=1 WHERE receiver=? AND sender=?",
                    (me, other))
    return jsonify([{'sender':m[0],'receiver':m[1],
                     'message':m[2],'timestamp':m[3],'attachment':m[4]} for m in msgs])

@app.route('/chat/send', methods=['POST'])
def chat_send():
    if 'phone' not in session:
        return jsonify(error='not logged in'), 401
    data = request.get_json()
    msg  = (data.get('message') or '').strip()
    recv = (data.get('receiver') or '').strip()
    attachment = data.get('attachment') or ''
    if not (msg or attachment) or not recv:
        return jsonify(error='missing fields'), 400
    ts = datetime.datetime.now().strftime('%H:%M')
    with get_db() as con:
        con.execute("INSERT INTO messages (sender, receiver, message, attachment) VALUES (?,?,?,?)",
                    (session['name'], recv, msg, attachment))
        notify(con, recv, 'chat', f'💬 New message from {session["name"]}',
               msg[:80] if msg else '📎 Sent an attachment', '/chat-page')
    socketio.emit('new_message',
                  {'sender': session['name'], 'receiver': recv,
                   'message': msg, 'attachment': attachment, 'timestamp': ts},
                  room=recv)
    return jsonify(ok=True)

@app.route('/chat/upload', methods=['POST'])
def chat_upload():
    if 'phone' not in session:
        return jsonify(error='not logged in'), 401
    file = request.files.get('file')
    if not file or file.filename == '':
        return jsonify(error='no file'), 400
    ext = file.filename.rsplit('.',1)[-1].lower() if '.' in file.filename else ''
    if ext not in ALLOWED_EXT:
        return jsonify(error='file type not allowed'), 400
    fname = secure_filename(f"{session['name']}_{int(_time.time())}.{ext}")
    path = os.path.join(app.config['UPLOAD_FOLDER'], fname)
    file.save(path)
    return jsonify(ok=True, url=f'/static/uploads/{fname}', is_image=ext in {'png','jpg','jpeg','gif','webp'})

@app.route('/chat/unread')
def chat_unread():
    if 'phone' not in session:
        return jsonify(count=0)
    with get_db() as con:
        count = con.execute(
            "SELECT COUNT(*) FROM messages WHERE receiver=? AND is_read=0",
            (session['name'],)
        ).fetchone()[0]
    return jsonify(count=count)

# ── AI HEALTH ASSISTANT (server-side Claude proxy) ────────────────────────────
@app.route('/ai-chat', methods=['POST'])
def ai_chat():
    if 'phone' not in session:
        return jsonify(error='not logged in'), 401
    body = request.get_json() or {}
    messages = body.get('messages', [])
    system = body.get('system', 'You are a helpful health assistant.')

    if not ANTHROPIC_API_KEY:
        return jsonify(reply="AI assistant isn't configured yet. Set the ANTHROPIC_API_KEY environment variable on the server to enable live responses.")

    try:
        r = requests.post(
            'https://api.anthropic.com/v1/messages',
            headers={
                'x-api-key': ANTHROPIC_API_KEY,
                'anthropic-version': '2023-06-01',
                'content-type': 'application/json'
            },
            json={'model':'claude-sonnet-4-20250514','max_tokens':500,'system':system,'messages':messages},
            timeout=20
        )
        data = r.json()
        reply = (data.get('content') or [{}])[0].get('text', "Sorry, I couldn't generate a response.")
        return jsonify(reply=reply)
    except Exception as e:
        return jsonify(reply="I'm having trouble connecting right now. Please try again shortly.")

# Legacy fallback chat endpoint (used if AI fetch fails entirely)
@app.route('/chat', methods=['POST'])
def chat_fallback():
    msg = request.form.get('message','')
    return jsonify(reply="Thanks for your message. Your doctor will follow up if needed. For emergencies, use the SOS button.")

# ── NOTIFICATIONS API ──────────────────────────────────────────────────────────
@app.route('/api/notifications')
def api_notifications():
    if 'phone' not in session:
        return jsonify([])
    with get_db() as con:
        rows = con.execute(
            "SELECT id, type, title, message, link, is_read, created_at FROM notifications WHERE recipient=? ORDER BY id DESC LIMIT 50",
            (session['name'],)
        ).fetchall()
    return jsonify([{'id':r[0],'type':r[1],'title':r[2],'message':r[3],
                     'link':r[4],'is_read':r[5],'created_at':r[6]} for r in rows])

@app.route('/api/notifications/read', methods=['POST'])
def api_notifications_read():
    if 'phone' not in session:
        return jsonify(ok=False), 401
    nid = request.get_json().get('id') if request.is_json else request.form.get('id')
    with get_db() as con:
        if nid:
            con.execute("UPDATE notifications SET is_read=1 WHERE id=? AND recipient=?", (nid, session['name']))
        else:
            con.execute("UPDATE notifications SET is_read=1 WHERE recipient=?", (session['name'],))
    return jsonify(ok=True)

@app.route('/api/notifications/unread')
def api_notifications_unread():
    if 'phone' not in session:
        return jsonify(count=0)
    with get_db() as con:
        count = con.execute("SELECT COUNT(*) FROM notifications WHERE recipient=? AND is_read=0",
                             (session['name'],)).fetchone()[0]
    return jsonify(count=count)

# ── FORGOT PASSWORD ────────────────────────────────────────────────────────────
@app.route('/forgot-password', methods=['GET','POST'])
def forgot_password():
    if request.method == 'POST':
        phone = request.form.get('phone','').strip()
        with get_db() as con:
            user = con.execute("SELECT id FROM users WHERE phone=?", (phone,)).fetchone()
            if not user:
                return render_template('forgotpassword.html', error='No account found with that phone number.')
            import secrets
            token = secrets.token_urlsafe(16)
            con.execute("INSERT INTO password_resets (phone, token) VALUES (?,?)", (phone, token))
        return redirect(f'/reset-password/{token}')
    return render_template('forgotpassword.html')

@app.route('/reset-password/<token>', methods=['GET','POST'])
def reset_password(token):
    with get_db() as con:
        row = con.execute("SELECT phone, used FROM password_resets WHERE token=?", (token,)).fetchone()
        if not row or row[1]:
            return render_template('forgotpassword.html', error='Reset link is invalid or already used.')
        phone = row[0]
        if request.method == 'POST':
            new_pw = request.form.get('password','')
            confirm = request.form.get('confirm','')
            if len(new_pw) < 6:
                return render_template('resetpassword.html', token=token, error='Password must be 6+ characters.')
            if new_pw != confirm:
                return render_template('resetpassword.html', token=token, error='Passwords do not match.')
            con.execute("UPDATE users SET password=? WHERE phone=?", (generate_password_hash(new_pw), phone))
            con.execute("UPDATE password_resets SET used=1 WHERE token=?", (token,))
            return redirect('/')
    return render_template('resetpassword.html', token=token)

# ── OTHER PAGES ──────────────────────────────────────────────────────────────

@app.route('/profile')
def profile():
    if 'phone' not in session:
        return redirect('/')
    return render_template('profile.html')

@app.route('/notifications')
def notifications():
    if 'phone' not in session:
        return redirect('/')
    return render_template('notification.html')

@app.route('/report')
def report():
    if 'phone' not in session:
        return redirect('/')
    return render_template('report.html')

@app.route('/landing')
def landing():
    return render_template('landing.html')

# ── SOCKET.IO ────────────────────────────────────────────────────────────────

@socketio.on('join')
def on_join(data):
    join_room(data.get('phone'))

@socketio.on('typing')
def on_typing(data):
    emit('user_typing', {'sender': data.get('sender')}, room=data.get('receiver'))

# ── 404 ERROR ────────────────────────────────────────────────────────────────

@app.errorhandler(404)
def not_found(e):
    return render_template('404.html'), 404

# ── MAIN ─────────────────────────────────────────────────────────────────────



# ── PATIENT: MEDICINE REMINDERS ──────────────────────────────
@app.route('/reminders')
def reminders():
    if 'phone' not in session or session.get('role') != 'patient':
        return redirect('/')
    return render_template('reminders.html')


# ── PATIENT: SYMPTOM CHECKER ─────────────────────────────────
@app.route('/symptom-checker')
def symptom_checker():
    if 'phone' not in session or session.get('role') != 'patient':
        return redirect('/')
    return render_template('symptom_checker.html')


# ── PATIENT: HEALTH REPORT PDF DOWNLOAD ──────────────────────
@app.route('/download-report')
def download_report():
    if 'phone' not in session or session.get('role') != 'patient':
        return redirect('/')
    from flask import make_response
    import datetime as dt
    name = session.get('name', 'Patient')
    with get_db() as con:
        records = con.execute(
            """SELECT heart_rate, spo2, temp, result, score, tips, timestamp
               FROM records WHERE submitted_by=? OR patient_name=?
               ORDER BY timestamp DESC LIMIT 20""",
            (name, name)
        ).fetchall()
        prescriptions = con.execute(
            """SELECT medication, dosage, duration, notes, severity, doctor_name, timestamp
               FROM prescriptions WHERE patient_name=? ORDER BY timestamp DESC LIMIT 10""",
            (name,)
        ).fetchall()
        appointments = con.execute(
            """SELECT doctor_name, date, time, status
               FROM appointments WHERE patient_name=? ORDER BY date DESC LIMIT 10""",
            (name,)
        ).fetchall()
    now = dt.datetime.now().strftime('%d %B %Y, %I:%M %p')
    lines = [
        '=' * 60,
        'HEALTHAI — PATIENT HEALTH REPORT',
        '=' * 60,
        f'Patient Name : {name}',
        f'Generated On : {now}',
        f'Phone        : {session.get("phone", "—")}',
        '',
        '─' * 60,
        'VITAL RECORDS',
        '─' * 60,
    ]
    if records:
        for i, r in enumerate(records, 1):
            hr, spo2, temp, result, score, tips, ts = r
            lines += [
                f'Record #{i}  [{ts}]',
                f'  Heart Rate : {hr} bpm',
                f'  SpO2       : {spo2}%',
                f'  Temp       : {temp}°C',
                f'  Result     : {result}',
                f'  Score      : {score}/100',
                f'  Tips       : {(tips or "").replace("|", " | ")}',
                '',
            ]
    else:
        lines += ['  No records found.', '']
    lines += ['─' * 60, 'PRESCRIPTIONS', '─' * 60]
    if prescriptions:
        for p in prescriptions:
            med, dose, dur, notes, sev, doc, ts = p
            lines += [
                f'  Medicine : {med}',
                f'  Dosage   : {dose}',
                f'  Duration : {dur}',
                f'  Severity : {sev}',
                f'  Notes    : {notes or "—"}',
                f'  Doctor   : Dr. {doc}',
                f'  Date     : {(ts or "")[:10]}',
                '',
            ]
    else:
        lines += ['  No prescriptions on record.', '']
    lines += ['─' * 60, 'APPOINTMENTS', '─' * 60]
    if appointments:
        for a in appointments:
            doc, date, time, status = a
            lines += [f'  {date} {time}  —  Dr. {doc}  [{status.upper()}]']
    else:
        lines += ['  No appointments found.']
    lines += [
        '', '=' * 60,
        'DISCLAIMER: This report is for informational purposes only.',
        'Always consult a qualified medical professional.',
        '=' * 60,
    ]
    content_txt = '\n'.join(lines)
    resp = make_response(content_txt)
    resp.headers['Content-Type'] = 'text/plain; charset=utf-8'
    resp.headers['Content-Disposition'] = f'attachment; filename="HealthReport_{name.replace(" ","_")}_{dt.date.today()}.txt"'
    return resp


# ── DOCTOR: PATIENT MEDICAL RECORDS ──────────────────────────
@app.route('/patient-records')
def patient_records():
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')
    patient_name = request.args.get('name', '')
    with get_db() as con:
        all_patients = con.execute(
            "SELECT DISTINCT patient_name FROM records ORDER BY patient_name"
        ).fetchall()
        records = prescriptions = appointments = []
        if patient_name:
            records = con.execute(
                """SELECT heart_rate, spo2, temp, result, score, tips, timestamp
                   FROM records WHERE patient_name=? ORDER BY timestamp DESC""",
                (patient_name,)
            ).fetchall()
            prescriptions = con.execute(
                """SELECT medication, dosage, duration, notes, severity, doctor_name, timestamp
                   FROM prescriptions WHERE patient_name=? ORDER BY timestamp DESC""",
                (patient_name,)
            ).fetchall()
            appointments = con.execute(
                """SELECT doctor_name, date, time, status
                   FROM appointments WHERE patient_name=? ORDER BY date DESC""",
                (patient_name,)
            ).fetchall()
    return render_template(
        'patient_records.html',
        all_patients=all_patients,
        patient_name=patient_name,
        records=records,
        prescriptions=prescriptions,
        appointments=appointments,
    )


# ── DOCTOR: AVAILABILITY SCHEDULE ────────────────────────────
@app.route('/availability')
def availability():
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')
    with get_db() as con:
        appointments = con.execute(
            "SELECT * FROM appointments WHERE doctor_name=? ORDER BY date, time",
            (session['name'],)
        ).fetchall()
    return render_template('doctor_availability.html', appointments=appointments)


# ── DOCTOR: ANALYTICS DASHBOARD ──────────────────────────────
@app.route('/doctor-analytics')
def doctor_analytics():
    if 'phone' not in session or session.get('role') != 'doctor':
        return redirect('/')
    with get_db() as con:
        all_records = con.execute(
            "SELECT patient_name, heart_rate, spo2, temp, result, score, timestamp FROM records ORDER BY timestamp ASC"
        ).fetchall()
        my_records = con.execute(
            "SELECT patient_name, heart_rate, spo2, temp, result, score, timestamp FROM records WHERE doctor_name=? ORDER BY timestamp ASC",
            (session['name'],)
        ).fetchall()
        risk_dist = con.execute(
            "SELECT result, COUNT(*) FROM records GROUP BY result"
        ).fetchall()
        patient_count = con.execute(
            "SELECT COUNT(DISTINCT patient_name) FROM records"
        ).fetchone()[0]
        my_patient_count = con.execute(
            "SELECT COUNT(DISTINCT patient_name) FROM records WHERE doctor_name=?",
            (session['name'],)
        ).fetchone()[0]
        appt_stats = con.execute(
            "SELECT status, COUNT(*) FROM appointments WHERE doctor_name=? GROUP BY status",
            (session['name'],)
        ).fetchall()
        presc_count = con.execute(
            "SELECT COUNT(*) FROM prescriptions WHERE doctor_name=?",
            (session['name'],)
        ).fetchone()[0]
    hr     = [r[1] for r in all_records]
    spo2   = [r[2] for r in all_records]
    temp   = [r[3] for r in all_records]
    score  = [r[5] for r in all_records]
    risk_labels = [r[0] for r in risk_dist]
    risk_counts = [r[1] for r in risk_dist]
    appt_dict = {r[0]: r[1] for r in appt_stats}
    return render_template(
        'doctor_analytics.html',
        all_records=all_records,
        my_records=my_records,
        patient_count=patient_count,
        my_patient_count=my_patient_count,
        presc_count=presc_count,
        hr=hr, spo2=spo2, temp=temp, score=score,
        risk_labels=risk_labels, risk_counts=risk_counts,
        appt_dict=appt_dict,
        total_records=len(all_records),
        my_records_count=len(my_records),
    )
# Initialize database for local and Render deployment
init_db()

if __name__ == '__main__':
    socketio.run(app, debug=True, port=5000)
