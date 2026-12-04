"""Campus Cinema: Python standard library only; local and LAN teaching demo."""
import json, sqlite3, threading, argparse, os, secrets, time, logging
import hashlib
from base64 import b64decode
import socket
import subprocess
import sys
from ipaddress import IPv4Address
from http.cookies import CookieError, SimpleCookie
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

from demo_movies import add_demo_movies, schedule_demo_movies

ROOT=Path(__file__).resolve().parent
if sys.platform == 'win32':
    data_parent = Path(os.getenv('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
else:
    data_parent = Path.home() / 'Library' / 'Application Support'
DATA_ROOT = Path(os.getenv('CAMPUS_CINEMA_DATA_DIR') or data_parent / 'CampusCinema')
DB = DATA_ROOT / 'cinema.db'
experiment_lock=threading.Lock()
ADMIN_WRITES = {'/api/movie', '/api/screening', '/api/hall', '/api/experiment',
                '/api/admin/order', '/api/admin/logout'}
SESSION_COOKIE = 'cinema_admin'
STUDENT_COOKIE = 'cinema_student'
PASSWORD_ITERATIONS = 600_000
SESSION_SECONDS = 8 * 60 * 60
HALL_COLUMNS = 10
MAX_HALL_SEATS = 500
MAX_POSTER_BYTES = 2 * 1024 * 1024
EXPIRED = "status='pending' AND created_at <= datetime('now', '-15 minutes')"


class CinemaServer(ThreadingHTTPServer):
    def __init__(self, address, username, password):
        self.admin_username = username.encode()
        self.admin_password = password.encode()
        self.sessions = {}
        self.session_lock = threading.Lock()
        super().__init__(address, Handler)
        self.lan_hostname, self.lan_addresses = lan_hosts() if address[0] == '0.0.0.0' else ('', [])

    def create_session(self, user_id=None):
        with self.session_lock:
            now = time.monotonic()
            self.sessions = {token: session for token, session in self.sessions.items()
                             if session[0] > now}
            token = secrets.token_urlsafe(32)
            self.sessions[token] = (now + SESSION_SECONDS, user_id)
            return token

    def session(self, token):
        with self.session_lock:
            session = self.sessions.get(token)
            if session is not None and session[0] > time.monotonic():
                return session
            self.sessions.pop(token, None)
            return None

    def is_admin(self, token):
        session = self.session(token)
        return session is not None and session[1] is None

    def student_id(self, token):
        session = self.session(token)
        return session[1] if session else None

    def end_session(self, token, student=False):
        with self.session_lock:
            session = self.sessions.get(token)
            if session is not None and (session[1] is not None) == student:
                self.sessions.pop(token)


class Connection(sqlite3.Connection):
    def __exit__(self,*args):
        try:return super().__exit__(*args)
        finally:self.close()

def connect(path=None):
    c=sqlite3.connect(path or DB,timeout=15,factory=Connection)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA foreign_keys=ON')
    return c

def init(path=None):
    with connect(path) as c:
        c.execute('PRAGMA journal_mode=WAL')
        c.execute('BEGIN IMMEDIATE')
        users = {row['name'] for row in c.execute('PRAGMA table_info(users)')}
        if users and 'username' not in users:
            c.execute('ALTER TABLE users ADD COLUMN username TEXT')
            c.execute('ALTER TABLE users ADD COLUMN password_salt BLOB')
            c.execute('ALTER TABLE users ADD COLUMN password_hash BLOB')
        columns = {row['name'] for row in c.execute('PRAGMA table_info(orders)')}
        migrate = bool(columns) and 'booking_id' not in columns
        if migrate:
            c.execute('ALTER TABLE orders RENAME TO orders_legacy')
            c.execute('DROP INDEX IF EXISTS uq_active_seat')
            c.execute('DROP INDEX IF EXISTS idx_orders_user')
        # Apply the schema and copy legacy data in the same transaction.
        schema = (ROOT/'schema.sql').read_text(encoding='utf-8')
        statement = ''
        for line in schema.splitlines(keepends=True):
            statement += line
            if sqlite3.complete_statement(statement):
                c.execute(statement)
                statement = ''
        hall_columns = {row['name'] for row in c.execute('PRAGMA table_info(halls)')}
        if 'size' in hall_columns:
            c.execute('ALTER TABLE halls DROP COLUMN size')
        if 'seat_count' not in hall_columns:
            c.execute('ALTER TABLE halls ADD COLUMN seat_count INTEGER NOT NULL DEFAULT 0 CHECK(seat_count>=0)')
            c.execute('''UPDATE halls SET seat_count =
                         (SELECT COUNT(*) FROM seats WHERE seats.hall_id=halls.id)''')
        if migrate:
            c.execute('''INSERT INTO orders(id,user_id,screening_id,hall_id,seat_id,status,amount,created_at)
                         SELECT id,user_id,screening_id,hall_id,seat_id,status,amount,created_at
                         FROM orders_legacy''')
            c.execute('DROP TABLE orders_legacy')
        seed(c)


def add_demo_halls(c):
    # Ten columns match the student seat map.
    layouts = [
        ('光影厅', 6),
        ('IMAX 激光厅', 16),
        ('4DX 动感厅', 8),
        ('Dolby Cinema 杜比影院', 14),
        ('ScreenX 全景厅', 12),
        ('CINITY 高帧率厅', 12),
        ('Onyx LED 影厅', 10),
        ('杜比全景声厅', 10),
        ('VIP 躺椅厅', 5),
        ('激光 3D 厅', 8),
    ]
    for name, row_count in layouts:
        count = row_count * HALL_COLUMNS
        hall = c.execute('INSERT INTO halls(name,seat_count) VALUES (?,?) ON CONFLICT(name) DO NOTHING',
                         (name, count))
        if hall.rowcount:
            add_hall_seats(c, hall.lastrowid, count)


def add_hall_seats(c, hall_id, count, start=0):
    c.executemany('INSERT INTO seats(hall_id,row_no,col_no) VALUES (?,?,?)',
                  ((hall_id, i // HALL_COLUMNS + 1, i % HALL_COLUMNS + 1)
                   for i in range(start, start + count)))


def seed(c):
    if not c.execute('SELECT 1 FROM users').fetchone():
        c.executemany('INSERT INTO users(id,name) VALUES (?,?)',[(i,f'同学 {i:02d}') for i in range(1,51)])
        add_demo_halls(c)
        schedule_demo_movies(c, add_demo_movies(c))

def rows(c,sql,args=()): return [dict(r) for r in c.execute(sql,args).fetchall()]

def release_expired(c):
    if c.execute('SELECT 1 FROM orders WHERE ' + EXPIRED + ' LIMIT 1').fetchone():
        c.execute("UPDATE orders SET status='cancelled' WHERE " + EXPIRED)


def sweep_expired(stop):
    while not stop.wait(5):
        try:
            with connect() as c:
                release_expired(c)
        except sqlite3.Error:
            logging.exception('释放过期待支付座位失败')


def book(user, screening, seats, path=None):
    if type(seats) is int:
        seats = [seats]
    if (not isinstance(seats, list) or not seats
            or any(type(seat) is not int or not 0 < seat < 2**63 for seat in seats)
            or len(set(seats)) != len(seats)):
        raise ValueError('请选择至少一个有效座位，座位不能重复')
    with connect(path) as c:
        c.execute('BEGIN IMMEDIATE')
        release_expired(c)
        show = c.execute('SELECT hall_id,price FROM screenings WHERE id=?', (screening,)).fetchone()
        if not show:
            raise ValueError('场次不存在')
        created_at = c.execute('SELECT CURRENT_TIMESTAMP').fetchone()[0]
        order_ids = []
        for seat in seats:
            cursor = c.execute('''INSERT INTO orders(user_id,screening_id,hall_id,seat_id,amount,created_at,booking_id)
                                  VALUES (?,?,?,?,?,?,?)''',
                               (user, screening, show['hall_id'], seat, show['price'],
                                created_at, order_ids[0] if order_ids else None))
            order_ids.append(cursor.lastrowid)
        if len(order_ids) > 1:
            c.execute('UPDATE orders SET booking_id=id WHERE id=?', (order_ids[0],))
        return {'id': order_ids[0], 'ids': order_ids, 'amount': show['price'] * len(seats),
                'message': '锁座成功，待模拟支付'}


def change_order(c, order_id, user, status):
    if status == 'refunded':
        refunded = c.execute(
            "UPDATE orders SET status='refunded' WHERE id=? AND user_id=? AND status='paid'",
            (order_id, user))
        if refunded.rowcount != 1:
            raise ValueError('仅能退还该用户已支付的票')
        c.execute('INSERT INTO refunds(order_id,amount) SELECT id,amount FROM orders WHERE id=?',
                  (order_id,))
        return
    if status not in ('paid', 'cancelled'):
        raise ValueError('状态不合法')
    updated = c.execute(
        """UPDATE orders SET status=?
           WHERE user_id=? AND status='pending' AND created_at > datetime('now', '-15 minutes')
             AND (id=? OR booking_id=(SELECT booking_id FROM orders WHERE id=?))""",
        (status, user, order_id, order_id))
    if not updated.rowcount:
        raise ValueError('仅能修改该用户的待支付订单')

def password_hash(password, salt):
    return hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, PASSWORD_ITERATIONS)


def student_credentials(data, register):
    username = data.get('username')
    password = data.get('password')
    if not isinstance(username, str) or not isinstance(password, str):
        raise ValueError('请输入用户名和密码')
    username = username.strip()
    if not 1 <= len(username) <= 32 or not 1 <= len(password) <= 128:
        raise ValueError('用户名须为 1–32 字符，密码须为 1–128 字符')
    # Encode before validation so malformed Unicode is rejected for both fields.
    username.encode('utf-8')
    password.encode('utf-8')
    if register:
        salt = secrets.token_bytes(16)
        digest = password_hash(password, salt)
        with connect() as c:
            cur = c.execute(
                'INSERT INTO users(name,username,password_salt,password_hash) VALUES(?,?,?,?) '
                'ON CONFLICT(username) DO NOTHING', (username, username, salt, digest))
            if not cur.rowcount:
                return None
            return cur.lastrowid
    with connect() as c:
        user = c.execute(
            'SELECT id,password_salt,password_hash FROM users WHERE username=?', (username,)).fetchone()
    digest = password_hash(password, user['password_salt'] if user else bytes(16))
    if user and secrets.compare_digest(digest, user['password_hash']):
        return user['id']
    return None


def decode_poster(encoded):
    try:
        image = b64decode(encoded, validate=True)
    except (ValueError, TypeError):
        raise ValueError('无法读取海报图片') from None
    if len(image) > MAX_POSTER_BYTES:
        raise ValueError('海报图片不能超过 2 MB')
    if image.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png', image
    if image.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg', image
    if image.startswith(b'RIFF') and image[8:16] in (b'WEBPVP8 ', b'WEBPVP8L', b'WEBPVP8X'):
        return 'image/webp', image
    raise ValueError('海报仅支持 JPG、PNG 或 WebP')


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def send_body(self, raw, content_type, status=200, cookie=None):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        if cookie is not None:
            name, value, max_age = cookie
            self.send_header('Set-Cookie',
                             f'{name}={value}; Path=/; Max-Age={max_age}; HttpOnly; SameSite=Strict')
        self.end_headers()
        self.wfile.write(raw)

    def reply(self,data,status=200,cookie=None):
        raw=json.dumps(data,ensure_ascii=False).encode()
        self.send_body(raw, 'application/json; charset=utf-8', status, cookie)

    def session_token(self, name=SESSION_COOKIE):
        try:
            cookie = SimpleCookie(self.headers.get('Cookie', '')).get(name)
        except CookieError:
            return None
        return cookie.value if cookie else None

    def require_admin(self):
        if self.server.is_admin(self.session_token()):
            return True
        self.reply({'error':'请先登录管理员账号'},401)
        return False

    def do_GET(self):
        p=urlparse(self.path);q=parse_qs(p.query, keep_blank_values=True)
        user = self.server.student_id(self.session_token(STUDENT_COOKIE))
        if p.path in ('/', '/admin', '/cinema.css'):
            file, kind = ('index.html' if user else 'student_login.html'), 'text/html'
            if p.path == '/admin':
                file = 'admin.html' if self.server.is_admin(self.session_token()) else 'admin_login.html'
            elif p.path == '/cinema.css':
                file, kind = 'cinema.css', 'text/css'
            content = (ROOT/file).read_bytes()
            if kind == 'text/html':
                links = []
                for ip in self.server.lan_addresses:
                    url = f'http://{ip}:{self.server.server_port}{p.path}'
                    links.append(f'<a href="{url}">{url}</a>')
                if links:
                    badge = '<div class="lan-access">局域网访问 ' + ' '.join(links) + '</div>'
                elif self.server.lan_hostname:
                    badge = '<div class="lan-access">未检测到局域网 IPv4 地址</div>'
                else:
                    badge = ''
                content = content.replace(b'<!-- LAN access -->', badge.encode('utf-8'), 1)
            self.send_body(content, kind+'; charset=utf-8')
            return
        if p.path in ('/api/results', '/api/admin/orders', '/api/admin/users') and not self.require_admin():
            return
        if not user and (p.path in ('/api/seats', '/api/orders') or
                         (p.path in ('/api/data', '/api/movie/poster') and
                          not self.server.is_admin(self.session_token()))):
            self.reply({'error':'请先登录学生账号'},401)
            return
        try:
            with connect() as c:
                if p.path=='/api/data':
                    data = {
                        'screenings': rows(c, 'SELECT * FROM screenings'),
                        'halls': rows(c, 'SELECT * FROM halls ORDER BY id'),
                    }
                    data['movies'] = rows(c, '''SELECT m.*, p.movie_id IS NOT NULL AS has_poster
                                                FROM movies m LEFT JOIN movie_posters p ON p.movie_id=m.id
                                                ORDER BY m.id''')
                    if user:
                        data['username'] = c.execute('SELECT name FROM users WHERE id=?', (user,)).fetchone()[0]
                    self.reply(data)
                elif p.path == '/api/movie/poster':
                    poster = c.execute('SELECT content_type, image FROM movie_posters WHERE movie_id=?',
                                       (int(q['id'][0]),)).fetchone()
                    if poster:
                        self.send_body(poster['image'], poster['content_type'])
                    else:
                        self.reply({'error':'这部电影暂无海报'},404)
                elif p.path=='/api/seats':
                    release_expired(c)
                    c.commit()
                    self.reply(rows(c,"SELECT s.*,o.id AS order_id FROM seats s JOIN screenings sc ON sc.hall_id=s.hall_id LEFT JOIN orders o ON o.seat_id=s.id AND o.screening_id=sc.id AND o.status IN ('pending','paid') WHERE sc.id=? ORDER BY row_no,col_no",(int(q['screening'][0]),)))
                elif p.path in ('/api/orders', '/api/admin/orders'):
                    release_expired(c)
                    c.commit()
                    sql='''SELECT o.*,u.name,m.title,s.starts_at,h.name hall,st.row_no,st.col_no,
                                  r.id AS refund_id,r.amount AS refund_amount,r.created_at AS refunded_at
                           FROM orders o JOIN users u ON u.id=o.user_id
                           JOIN screenings s ON s.id=o.screening_id JOIN movies m ON m.id=s.movie_id
                           JOIN halls h ON h.id=o.hall_id JOIN seats st ON st.id=o.seat_id
                           LEFT JOIN refunds r ON r.order_id=o.id'''
                    args=()
                    if p.path == '/api/orders': sql+=' WHERE o.user_id=?';args=(user,)
                    self.reply(rows(c,sql+' ORDER BY o.id DESC',args))
                elif p.path == '/api/admin/users':
                    self.reply(rows(c, 'SELECT id,username FROM users WHERE username IS NOT NULL ORDER BY id DESC'))
                elif p.path=='/api/results':
                    f=DATA_ROOT/'results.json';self.reply(json.loads(f.read_text(encoding='utf-8')) if f.exists() else {})
                else:self.reply({'error':'路径不存在'},404)
        except (ValueError,KeyError,sqlite3.Error) as e:self.reply({'error':str(e)},400)
    def do_POST(self):
        try:
            p=urlparse(self.path).path
            if p in ADMIN_WRITES and not self.require_admin():
                return
            if self.headers.get('Origin') and self.headers['Origin'] != 'http://'+self.headers.get('Host',''): raise ValueError('仅允许同源请求')
            n=int(self.headers.get('Content-Length',0))
            limit = 10000 + 4 * ((MAX_POSTER_BYTES + 2) // 3) if p == '/api/movie' else 10000
            if not 0 <= n <= limit: raise ValueError('请求大小不合法')
            d=json.loads(self.rfile.read(n)) if n else {}
            if not isinstance(d, dict): raise ValueError('请求必须是 JSON 对象')
            if p == '/api/admin/login':
                username = str(d.get('username', '')).encode()
                password = str(d.get('password', '')).encode()
                if not (secrets.compare_digest(username, self.server.admin_username)
                        and secrets.compare_digest(password, self.server.admin_password)):
                    self.reply({'error':'管理员账号或密码错误'},401)
                    return
                self.server.end_session(self.session_token())
                token = self.server.create_session()
                self.reply({'message':'登录成功'},cookie=(SESSION_COOKIE, token, SESSION_SECONDS))
                return
            if p == '/api/admin/logout':
                self.server.end_session(self.session_token())
                self.reply({'message':'已退出登录'},cookie=(SESSION_COOKIE, '', 0))
                return
            if p in ('/api/student/register', '/api/student/login'):
                register = p.endswith('/register')
                user = student_credentials(d, register)
                if user is None:
                    self.reply({'error':'用户名已被注册' if register else '用户名或密码错误'},
                               409 if register else 401)
                    return
                previous = self.session_token(STUDENT_COOKIE)
                self.server.end_session(previous, student=True)
                token = self.server.create_session(user)
                self.reply({'message':'注册成功' if register else '登录成功'},
                           201 if register else 200, (STUDENT_COOKIE, token, SESSION_SECONDS))
                return
            if p == '/api/student/logout':
                self.server.end_session(self.session_token(STUDENT_COOKIE), student=True)
                self.reply({'message':'已退出登录'}, cookie=(STUDENT_COOKIE, '', 0))
                return
            user = self.server.student_id(self.session_token(STUDENT_COOKIE))
            if p in ('/api/book', '/api/order') and not user:
                self.reply({'error':'请先登录学生账号'},401)
                return
            if p == '/api/book':
                seats = d['seats'] if 'seats' in d else [int(d['seat'])]
                if not isinstance(seats, list):
                    raise ValueError('seats 必须是座位数组')
                self.reply(book(user, int(d['screening']), seats))
                return
            if p=='/api/experiment':
                if not experiment_lock.acquire(False):self.reply({'error':'实验正在运行，请稍后刷新'},409);return
                try:
                    from experiments import run
                    self.reply(run())
                finally:experiment_lock.release()
                return
            with connect() as c:
                if p in ('/api/order', '/api/admin/order'):
                    change_order(c, int(d['id']), user if p == '/api/order' else int(d['user']), d['status'])
                elif p=='/api/movie':
                    if d.get('action')=='delete':c.execute('DELETE FROM movies WHERE id=?',(int(d['id']),))
                    else:
                        title=str(d['title']).strip();duration=int(d['duration'])
                        if not title or len(title)>80 or not 1<=duration<=600:raise ValueError('请输入有效片名和 1–600 分钟片长')
                        values=(title,duration,str(d['genre']),str(d.get('description','')))
                        poster = decode_poster(d['poster']) if 'poster' in d else None
                        if d.get('id'):
                            movie_id = int(d['id'])
                            c.execute('UPDATE movies SET title=?,duration=?,genre=?,description=? WHERE id=?',
                                      values+(movie_id,))
                        else:
                            movie_id = c.execute('INSERT INTO movies(title,duration,genre,description) VALUES (?,?,?,?)',
                                                 values).lastrowid
                        if poster:
                            c.execute('''INSERT INTO movie_posters(movie_id,content_type,image) VALUES (?,?,?)
                                         ON CONFLICT(movie_id) DO UPDATE SET
                                         content_type=excluded.content_type,image=excluded.image''',
                                      (movie_id, *poster))
                elif p == '/api/hall':
                    c.execute('BEGIN IMMEDIATE')
                    hall_id = int(d['id']) if d.get('id') else None
                    hall = c.execute('SELECT id FROM halls WHERE id=?', (hall_id,)).fetchone()
                    if hall_id is not None and not hall:
                        self.reply({'error':'影厅不存在'},404)
                        return
                    if d.get('action') == 'delete':
                        if hall_id is None:
                            raise ValueError('请选择影厅')
                        if c.execute('SELECT 1 FROM screenings WHERE hall_id=?', (hall_id,)).fetchone():
                            self.reply({'error':'该影厅已有场次，请先处理关联场次。'},409)
                            return
                        c.execute('DELETE FROM seats WHERE hall_id=?', (hall_id,))
                        c.execute('DELETE FROM halls WHERE id=?', (hall_id,))
                    else:
                        name = str(d['name']).strip()
                        if not name:
                            raise ValueError('影厅名称不能为空')
                        requested = d.get('seat_count', 100 if not hall else None)
                        if (requested is not None or 'seat_count' in d) and (
                            type(requested) not in (str, int) or
                            not str(requested).strip().isdecimal() or
                            not 1 <= int(requested) <= MAX_HALL_SEATS
                        ):
                            raise ValueError(f'座位数必须是 1 至 {MAX_HALL_SEATS} 的整数')
                        if hall:
                            seats = c.execute('''SELECT id,row_no,col_no FROM seats
                                                 WHERE hall_id=? ORDER BY row_no,col_no''',
                                              (hall_id,)).fetchall()
                            count = len(seats) if requested is None else int(requested)
                            if count < len(seats):
                                try:
                                    c.executemany('DELETE FROM seats WHERE id=?',
                                                  ((seat['id'],) for seat in seats[count:]))
                                except sqlite3.IntegrityError as error:
                                    if error.sqlite_errorcode != sqlite3.SQLITE_CONSTRAINT_FOREIGNKEY:
                                        raise
                                    c.rollback()
                                    self.reply({'error':'末尾要移除的座位有关联订单，无法减少到该座位数。'},409)
                                    return
                            elif count > len(seats):
                                start = max(((seat['row_no'] - 1) * HALL_COLUMNS + seat['col_no']
                                             for seat in seats), default=0)
                                add_hall_seats(c, hall_id, count - len(seats), start)
                            c.execute('UPDATE halls SET name=?,seat_count=? WHERE id=?', (name, count, hall_id))
                        else:
                            count = int(requested)
                            hall_id = c.execute('INSERT INTO halls(name,seat_count) VALUES (?,?)',
                                                (name, count)).lastrowid
                            add_hall_seats(c, hall_id, count)
                elif p == '/api/screening':
                    from datetime import datetime
                    c.execute('BEGIN IMMEDIATE')
                    screening_id = int(d['id']) if d.get('id') else None
                    deleting = d.get('action') == 'delete'
                    if deleting and screening_id is None:
                        raise ValueError('请选择场次')
                    if screening_id is not None:
                        if not c.execute('SELECT 1 FROM screenings WHERE id=?', (screening_id,)).fetchone():
                            self.reply({'error':'场次不存在'},404)
                            return
                        if c.execute('SELECT 1 FROM orders WHERE screening_id=?', (screening_id,)).fetchone():
                            self.reply({'error':'已有订单的场次不可修改或删除。'},409)
                            return
                    if deleting:
                        c.execute('DELETE FROM screenings WHERE id=?', (screening_id,))
                    else:
                        starts = datetime.fromisoformat(d['starts_at']).strftime('%Y-%m-%d %H:%M')
                        values = (int(d['movie_id']), int(d['hall_id']), starts, int(d['price']))
                        if screening_id is None:
                            c.execute('INSERT INTO screenings(movie_id,hall_id,starts_at,price) VALUES (?,?,?,?)', values)
                        else:
                            c.execute('UPDATE screenings SET movie_id=?,hall_id=?,starts_at=?,price=? WHERE id=?',
                                      values + (screening_id,))
                else:raise ValueError('未知操作')
                c.commit()
            self.reply({'message':'操作成功'})
        except sqlite3.IntegrityError as e:
            if str(e) == 'screening_overlap':
                self.reply({'error':'同一影厅的放映时间重叠，请调整场次或片长。'},409)
            else:
                self.reply({'error':'座位已被占用，或操作违反外键/唯一约束。请刷新重试。','detail':str(e)},409)
        except (ValueError,KeyError,TypeError,sqlite3.Error) as e:self.reply({'error':str(e)},400)

def mac_setting(*command):
    try:
        return subprocess.check_output(command, text=True, stderr=subprocess.DEVNULL,
                                       timeout=2).strip()
    except (OSError, subprocess.SubprocessError):
        return ''


def lan_hosts():
    hostname = socket.gethostname()
    addresses = []
    if sys.platform == 'darwin':
        label = mac_setting('/usr/sbin/scutil', '--get', 'LocalHostName')
        hostname = label + '.local' if label else hostname
        for interface in ('en0', 'en1'):
            address = mac_setting('/usr/sbin/ipconfig', 'getifaddr', interface)
            if address:
                addresses.append(address)
    try:
        addresses.extend(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    # A UDP route lookup selects a local interface without sending a packet.
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as route:
        try:
            route.connect(('192.0.2.1', 9))
            addresses.append(route.getsockname()[0])
        except OSError:
            pass
    ips = [ip for ip in dict.fromkeys(addresses)
           if not IPv4Address(ip).is_loopback and not IPv4Address(ip).is_unspecified]
    return hostname, ips


if __name__=='__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8766)
    network = parser.add_mutually_exclusive_group()
    network.add_argument('--lan', dest='lan', action='store_true', help='enable LAN access (default)')
    network.add_argument('--local-only', dest='lan', action='store_false', help='listen on localhost only')
    parser.set_defaults(lan=True)
    args = parser.parse_args()
    username = os.getenv('CINEMA_ADMIN_USER') or 'admin'
    password = os.getenv('CINEMA_ADMIN_PASSWORD') or (ROOT/'demo-password.txt').read_text(encoding='utf-8').strip()
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    init()
    host = '0.0.0.0' if args.lan else '127.0.0.1'
    with CinemaServer((host,args.port), username, password) as server:
        with connect() as c:
            release_expired(c)
        base = f'http://127.0.0.1:{server.server_port}'
        print(f'Student: {base}/\nAdmin:   {base}/admin\nAdmin username: {username}', flush=True)
        if args.lan:
            hostname, addresses = server.lan_hostname, server.lan_addresses
            print(f'LAN name (if resolved by client): http://{hostname}:{server.server_port}/')
            for address in addresses:
                print(f'LAN IP: http://{address}:{server.server_port}/')
            if not addresses:
                print('Check the Wi-Fi IPv4 address in network settings.')
            sys.stdout.flush()
        if not os.getenv('CAMPUS_CINEMA_NO_BROWSER'):
            import webbrowser
            threading.Thread(target=webbrowser.open, args=(base + '/',), daemon=True).start()
        stop = threading.Event()
        sweeper = threading.Thread(target=sweep_expired, args=(stop,), daemon=True)
        sweeper.start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            sweeper.join()
