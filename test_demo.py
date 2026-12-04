"""Integration checks with a disposable database; never touch cinema.db."""
import unittest,tempfile,threading,json,time,urllib.request,urllib.error
import os
import shutil
import subprocess
import sys
from base64 import b64decode, b64encode
from pathlib import Path
from unittest.mock import patch
import app

class DemoTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(prefix='cinema_test_');cls.original=app.DB;app.DB=Path(cls.tmp.name)/'test.db';app.init()
        cls.server=app.CinemaServer(('127.0.0.1',0),'test-admin','test-password');cls.url='http://127.0.0.1:'+str(cls.server.server_port)
        cls.student_cookies = {i: f'{app.STUDENT_COOKIE}={cls.server.create_session(i)}' for i in range(1, 8)}
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join();app.DB=cls.original;cls.tmp.cleanup()
    def request(self,path,data=None,cookie=None):
        headers = {'Content-Type':'application/json'}
        if cookie:
            headers['Cookie'] = cookie
        req=urllib.request.Request(self.url+path,data=json.dumps(data).encode() if data is not None else None,headers=headers)
        try:
            response = urllib.request.urlopen(req)
        except urllib.error.HTTPError as e:
            response = e
        with response:
            body = response.read().decode()
            if response.headers.get_content_type() == 'application/json':
                body = json.loads(body)
            return response.status, body, response.headers

    def req(self,path,data=None,cookie=None):
        if cookie is None:
            query = urllib.parse.parse_qs(urllib.parse.urlsplit(path).query)
            user = (data or {}).get('user') or int(query.get('user', ['0'])[0])
            if user or path.startswith('/api/seats?'):
                cookie = self.student_cookies.get(user or 1)
        return self.request(path,data,cookie)[:2]

    def login(self):
        code, _, headers = self.request('/api/admin/login', {'username':'test-admin','password':'test-password'})
        self.assertEqual(code, 200)
        cookie = headers['Set-Cookie']
        for flag in ('HttpOnly', 'SameSite=Strict', 'Max-Age=28800'):
            self.assertIn(flag, cookie)
        return cookie.split(';')[0]
    def test_01_booking_lifecycle(self):
        code,r=self.req('/api/book',{'user':1,'screening':1,'seat':1});self.assertEqual(code,200);oid=r['id']
        self.assertEqual(self.req('/api/book',{'user':2,'screening':1,'seat':1})[0],409)
        self.assertEqual(self.req('/api/order',{'user':2,'id':oid,'status':'cancelled'})[0],400)
        self.assertEqual(self.req('/api/order',{'user':1,'id':oid,'status':'cancelled'})[0],200)
        code,r=self.req('/api/book',{'user':2,'screening':1,'seat':1});self.assertEqual(code,200)
        self.assertEqual(self.req('/api/order',{'user':2,'id':r['id'],'status':'paid'})[0],200)
        self.assertEqual(self.req('/api/order',{'user':2,'id':r['id'],'status':'cancelled'})[0],400)
        self.assertEqual(self.req('/api/book',{'user':1,'screening':2,'seat':1})[0],200)
        self.assertEqual(self.req('/api/book',{'user':999,'screening':1,'seat':2})[0],401)
        self.assertEqual(self.req('/api/book',{'user':1,'screening':1,'seat':999})[0],409)
        code,seats=self.req('/api/seats?screening=1');self.assertEqual(len(seats),60);self.assertIsNotNone(seats[0]['order_id'])
    def test_multi_seat_conflict_and_refund(self):
        data = {'user':6, 'screening':1}
        self.assertEqual(self.req('/api/book', {**data, 'seats':[30,30]})[0], 400)
        code, booking = self.req('/api/book', {**data, 'seats':[30,31]})
        self.assertEqual(code, 200)
        self.assertEqual(self.req('/api/book', {**data, 'user':7, 'seats':[32,31]})[0], 409)
        self.assertEqual(self.req('/api/orders?user=7')[1], [])
        seats = {seat['id']:seat['order_id'] for seat in self.req('/api/seats?screening=1')[1]}
        self.assertIsNone(seats[32])
        order = {'id':booking['id'], 'user':6}
        self.assertEqual(self.req('/api/order', {**order, 'status':'refunded'})[0], 400)
        self.assertEqual(self.req('/api/order', {**order, 'status':'paid'})[0], 200)
        self.assertEqual(self.req('/api/order', {**order, 'user':7, 'status':'refunded'})[0], 400)
        self.assertEqual(self.req('/api/order', {**order, 'status':'refunded'})[0], 200)
        self.assertEqual(self.req('/api/order', {**order, 'status':'refunded'})[0], 400)
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM refunds WHERE order_id=?',
                                        (order['id'],)).fetchone()[0], 1)
        self.assertEqual(self.req('/api/book', {**data, 'user':7, 'seats':[30,32]})[0], 200)

    def test_02_movie_crud(self):
        cookie = self.login()
        d={'title':'test','duration':100,'genre':'test','description':'test'}
        self.assertEqual(self.req('/api/movie',d,cookie)[0],200)
        movies=self.req('/api/data',cookie=cookie)[1]['movies'];mid=next(x['id'] for x in movies if x['title']=='test')
        d.update(id=mid,title='changed');self.assertEqual(self.req('/api/movie',d,cookie)[0],200)
        self.assertEqual(next(x['title'] for x in self.req('/api/data',cookie=cookie)[1]['movies'] if x['id']==mid),'changed')
        self.assertEqual(self.req('/api/movie',{'id':mid,'action':'delete'},cookie)[0],200)
        self.assertEqual(self.req('/api/movie',{'id':1,'action':'delete'},cookie)[0],409)
        self.assertEqual(self.req('/api/movie',{**d,'duration':0},cookie)[0],400)
    def test_demo_catalog(self):
        from demo_movies import MOVIES, POSTERS

        student = self.student_cookies[1]
        catalog = self.req('/api/data', cookie=student)[1]
        movies = {movie['title']:movie for movie in catalog['movies']}
        scheduled = {screening['movie_id'] for screening in catalog['screenings']}
        self.assertEqual(len(MOVIES), 20)
        for poster, title, *_ in MOVIES:
            with self.subTest(title=title):
                movie = movies[title]
                self.assertTrue(movie['has_poster'])
                self.assertIn(movie['id'], scheduled)
                request = urllib.request.Request(
                    f"{self.url}/api/movie/poster?id={movie['id']}", headers={'Cookie':student})
                with urllib.request.urlopen(request) as response:
                    self.assertEqual(response.headers.get_content_type(), 'image/jpeg')
                    self.assertEqual(response.read(), (POSTERS/f'{poster}.jpg').read_bytes())

    def test_movie_poster(self):
        admin = self.login()
        student = self.student_cookies[1]
        png = ('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAIAAACQd1PeAAAADElEQV'
               'R4nGNgaPgPAAIDAYAkYfWXAAAAAElFTkSuQmCC')
        movie = {'title':'poster test','duration':100,'genre':'test'}
        self.assertIn('id="moviePoster"', self.req('/admin', cookie=admin)[1])
        self.assertIn('/api/movie/poster?id=', self.req('/', cookie=student)[1])
        self.assertEqual(self.req('/api/movie', {**movie, 'poster':png}, student)[0], 401)
        self.assertEqual(self.req('/api/movie', movie, admin)[0], 200)
        movies = self.req('/api/data', cookie=student)[1]['movies']
        saved = next(item for item in movies if item['title'] == movie['title'])
        self.assertFalse(saved['has_poster'])
        movie['id'] = saved['id']
        path = f"/api/movie/poster?id={movie['id']}"
        self.assertEqual(self.req(path, cookie=student)[0], 404)
        self.assertEqual(self.req('/api/movie', {**movie, 'poster':png}, admin)[0], 200)
        self.assertEqual(self.req('/api/movie', {**movie, 'poster':'YWJj'}, admin)[0], 400)
        oversized = b64encode(b'0' * (app.MAX_POSTER_BYTES + 1)).decode()
        self.assertEqual(self.req('/api/movie', {**movie, 'poster':oversized}, admin)[0], 400)
        self.assertEqual(self.req('/api/movie', movie, admin)[0], 200)
        app.init()
        movies = self.req('/api/data', cookie=student)[1]['movies']
        self.assertTrue(next(item['has_poster'] for item in movies if item['id'] == movie['id']))
        request = urllib.request.Request(self.url + path, headers={'Cookie':student})
        with urllib.request.urlopen(request) as response:
            self.assertEqual(response.headers.get_content_type(), 'image/png')
            self.assertEqual(response.read(), b64decode(png))
        self.assertEqual(self.req('/api/movie', {'id':movie['id'], 'action':'delete'}, admin)[0], 200)
        self.assertEqual(self.req(path, cookie=student)[0], 404)

    def test_03_hall_foreign_key(self):
        halls = self.req('/api/data', cookie=self.login())[1]['halls']
        self.assertEqual(len(halls), 10)
        self.assertIn('IMAX 激光厅', {hall['name'] for hall in halls})
        with app.connect() as c:
            seat = c.execute('SELECT id FROM seats WHERE hall_id=2 ORDER BY id LIMIT 1').fetchone()[0]
        self.assertEqual(self.req('/api/book',{'user':1,'screening':1,'seat':seat})[0],409)
    def test_04_screening(self):
        cookie = self.login()
        d={'movie_id':1,'hall_id':1,'starts_at':'2026-11-21T12:00','price':1000}
        self.assertEqual(self.req('/api/screening',d,cookie)[0],200)
        self.assertEqual(self.req('/api/screening',d,cookie)[0],409)
        self.assertEqual(self.req('/api/screening',{**d,'starts_at':'bad'},cookie)[0],400)
        self.assertEqual(self.req('/api/hall',{'id':1,'name':'changed'},cookie)[0],200)
        screening = next(s for s in self.req('/api/data',cookie=cookie)[1]['screenings'] if s['starts_at']=='2026-11-21 12:00')
        code, order = self.req('/api/book', {'user':3,'screening':screening['id'],'seat':1})
        self.assertEqual(code, 200)
        self.assertIn(order['id'], [o['id'] for o in self.req('/api/admin/orders',cookie=cookie)[1]])
        self.assertIn(order['id'], [o['id'] for o in self.req('/api/orders?user=3')[1]])

    def test_screening_time_overlap(self):
        admin = self.login()
        first = {'movie_id':1, 'hall_id':2, 'starts_at':'2035-01-01T10:00', 'price':2500}
        self.assertEqual(self.req('/api/screening', first, admin)[0], 200)
        overlap = {**first, 'movie_id':2, 'starts_at':'2035-01-01T09:30'}
        status, error = self.req('/api/screening', overlap, admin)
        self.assertEqual(status, 409)
        self.assertIn('放映时间重叠', error['error'])
        self.assertEqual(self.req('/api/screening', {**overlap, 'hall_id':3}, admin)[0], 200)
        self.assertEqual(self.req('/api/screening', {**first, 'starts_at':'2035-01-01T12:21'}, admin)[0], 409)
        self.assertEqual(self.req('/api/screening', {**first, 'starts_at':'2035-01-01T12:22'}, admin)[0], 200)
        data = self.req('/api/data', cookie=admin)[1]
        first_id = next(show['id'] for show in data['screenings'] if show['starts_at'] == '2035-01-01 10:00')
        self.assertEqual(self.req('/api/screening', {**first, 'id':first_id}, admin)[0], 200)
        moved = {**first, 'id':first_id, 'starts_at':'2035-01-01T10:01'}
        self.assertEqual(self.req('/api/screening', moved, admin)[0], 409)
        movie = next(movie for movie in data['movies'] if movie['id'] == first['movie_id'])
        self.assertEqual(self.req('/api/movie', {**movie, 'duration':143}, admin)[0], 409)

    def test_hall_and_screening_crud(self):
        admin = self.login()
        self.assertEqual(self.req('/api/hall', {'name':'CRUD hall','seat_count':60}, admin)[0], 200)
        hall = next(h for h in self.req('/api/data', cookie=admin)[1]['halls'] if h['name'] == 'CRUD hall')
        hall_id = hall['id']
        self.assertEqual(hall['seat_count'], 60)
        self.assertNotIn('size', hall)
        self.assertEqual(self.req('/api/hall', {'id':hall_id,'name':'Renamed hall','seat_count':'73'}, admin)[0], 200)
        hall = next(h for h in self.req('/api/data', cookie=admin)[1]['halls'] if h['id'] == hall_id)
        self.assertEqual((hall['name'], hall['seat_count']), ('Renamed hall', 73))
        show = {'movie_id':1,'hall_id':hall_id,'starts_at':'2035-01-02T12:00','price':2500}
        self.assertEqual(self.req('/api/screening', show, admin)[0], 200)
        catalog = self.req('/api/data', cookie=admin)[1]
        screening = next(s for s in catalog['screenings'] if s['hall_id'] == hall_id)
        self.assertTrue(next(m['has_poster'] for m in catalog['movies'] if m['id'] == screening['movie_id']))
        self.assertEqual(self.req('/api/screening', {**show,'id':screening['id'],'price':3000}, admin)[0], 200)
        seat_url = f"/api/seats?screening={screening['id']}"
        seats = self.req(seat_url)[1]
        self.assertEqual(len(seats), 73)
        self.assertEqual((seats[-1]['row_no'], seats[-1]['col_no']), (8, 3))
        edit = {'id':hall_id,'name':'Renamed hall','seat_count':65}
        self.assertEqual(self.req('/api/hall', edit, admin)[0], 200)
        self.assertEqual(self.req(seat_url)[1], seats[:65])
        self.assertEqual(self.req('/api/hall', {**edit, 'seat_count':65.5}, admin)[0], 400)
        code, booking = self.req('/api/book', {'user':1,'screening':screening['id'],
                                              'seats':[seats[64]['id']]})
        self.assertEqual(code, 200)
        self.assertEqual(self.req('/api/hall', {**edit, 'seat_count':63}, admin)[0], 409)
        after = self.req(seat_url)[1]
        self.assertEqual([seat['id'] for seat in after], [seat['id'] for seat in seats[:65]])
        self.assertEqual(after[-1]['order_id'], booking['id'])
        with app.connect() as db:
            self.assertEqual(db.execute('SELECT seat_count FROM halls WHERE id=?',
                                        (hall_id,)).fetchone()[0], 65)
            db.execute('DELETE FROM orders WHERE id=?', (booking['id'],))
        self.assertEqual(self.req('/api/hall', {'id':hall_id,'action':'delete'}, admin)[0], 409)
        self.assertEqual(self.req('/api/screening', {'id':screening['id'],'action':'delete'}, admin)[0], 200)
        self.assertEqual(self.req('/api/hall', {'id':hall_id,'action':'delete'}, admin)[0], 200)
        catalog = self.req('/api/data', cookie=admin)[1]
        self.assertNotIn(hall_id, {h['id'] for h in catalog['halls']})
        self.assertNotIn(screening['id'], {s['id'] for s in catalog['screenings']})
        with app.connect() as db:
            self.assertFalse(db.execute('SELECT 1 FROM seats WHERE hall_id=?', (hall_id,)).fetchone())
        self.assertEqual(self.req('/api/screening', {'id':1,'action':'delete'}, admin)[0], 409)

    def test_05_pages_and_authorization(self):
        _, home = self.req('/')
        self.assertIn('Campus Cinema', home)
        for marker in ('/admin','影院管理','性能实验','全部订单','/api/results'):
            self.assertNotIn(marker, home)
        self.assertIn('管理员登录', self.req('/admin')[1])
        for path in ('/api/movie','/api/screening','/api/hall','/api/experiment','/api/admin/order','/api/admin/logout'):
            with self.subTest(path=path):
                self.assertEqual(self.req(path,{})[0],401)
        for path in ('/api/results','/api/orders','/api/orders?all=1'):
            self.assertEqual(self.req(path)[0],401)
        self.assertEqual(self.req('/api/orders?user=')[0],401)
        for path in ('/admin.html','/results.json','/cinema.db','/性能对比.csv'):
            self.assertEqual(self.req(urllib.parse.quote(path))[0],404)
        self.assertEqual(self.req('/api/admin/login',{'username':'test-admin','password':'wrong'})[0],401)
        cookie = self.login()
        status, admin_page = self.req('/admin', cookie=cookie)
        self.assertEqual(status, 200)
        self.assertIn('退出登录', admin_page)
        self.assertIn('data-page="lab">模拟实验</button>', admin_page)
        self.assertIn('这次结果怎么看', admin_page)
        self.assertIn('data-page="model">ER</button>', admin_page)
        self.assertIn('<title id="er-title">校园影院数据库 ER 图</title>', admin_page)
        self.assertIn('0..1 表示零或一条，0..N 表示零到多条', admin_page)
        self.assertNotIn('<h2>SQL 实例</h2>', admin_page)
        for marker in ('海报 · movie_posters', '退款 · refunds', 'class="er-relationships"',
                       '<ellipse ', 'class="er-key"'):
            self.assertIn(marker, admin_page)
        self.assertEqual(self.req('/api/results',cookie=cookie)[0],200)
        code, _, headers = self.request('/api/admin/logout',{},cookie)
        self.assertEqual(code,200)
        self.assertIn('Max-Age=0',headers['Set-Cookie'])
        self.assertIn('管理员登录',self.req('/admin',cookie=cookie)[1])
        self.assertEqual(self.req('/api/admin/orders',cookie=cookie)[0],401)
        with patch.object(app, 'SESSION_SECONDS', 0):
            code, _, headers = self.request('/api/admin/login',{'username':'test-admin','password':'test-password'})
        self.assertEqual(code,200)
        expired = headers['Set-Cookie'].split(';')[0]
        self.assertEqual(self.req('/api/results',cookie=expired)[0],401)
    def test_student_registration_and_order_ownership(self):
        for path in ('/api/data', '/api/seats?screening=1', '/api/orders?user=1'):
            self.assertEqual(self.request(path)[0], 401)
        self.assertEqual(self.request('/api/book', {'screening':1, 'seats':[40]})[0], 401)
        credentials = {'username':'测试学生', 'password':'demo-test-password'}
        register = '/api/student/register'
        login = '/api/student/login'
        code, _, headers = self.request(register, credentials)
        self.assertEqual(code, 201)
        cookie = headers['Set-Cookie'].split(';')[0]
        self.assertIn('HttpOnly', headers['Set-Cookie'])
        self.assertIn('选片 · 购票', self.request('/', cookie=cookie)[1])
        self.assertEqual(self.request(register, credentials)[0], 409)
        self.assertEqual(self.request(login, {**credentials, 'password':'wrong'})[0], 401)
        with app.connect() as db:
            user = db.execute('SELECT * FROM users WHERE username=?',
                              (credentials['username'],)).fetchone()
            self.assertNotEqual(user['password_hash'], credentials['password'].encode())
            self.assertEqual(user['password_hash'],
                             app.password_hash(credentials['password'], user['password_salt']))
        self.assertNotIn('users', self.request('/api/data', cookie=cookie)[1])
        code, booking, _ = self.request('/api/book', {'user':1,'screening':1,'seats':[40]}, cookie)
        self.assertEqual(code, 200)
        orders = self.request('/api/orders?user=1', cookie=cookie)[1]
        self.assertEqual([o['user_id'] for o in orders], [user['id']])
        self.assertEqual(self.request('/api/order', {'id':booking['id'], 'user':user['id'],
                                 'status':'paid'}, self.student_cookies[1])[0], 400)
        self.assertEqual(self.request('/api/admin/orders', cookie=cookie)[0], 401)
        self.assertEqual(self.request('/api/admin/users')[0], 401)
        self.assertEqual(self.request('/api/admin/users', cookie=cookie)[0], 401)
        admin_cookie = self.login()
        self.assertEqual(self.request('/api/admin/users', cookie=admin_cookie)[1],
                         [{'id':user['id'], 'username':credentials['username']}])
        admin_orders = self.request('/api/admin/orders', cookie=admin_cookie)[1]
        self.assertIn(booking['id'], [order['id'] for order in admin_orders])

        self.assertEqual(self.request('/api/student/logout', {}, cookie)[0], 200)
        self.assertIn('注册并登录', self.request('/', cookie=cookie)[1])
        self.assertEqual(self.request('/api/orders', cookie=cookie)[0], 401)
        self.assertEqual(self.request(login, credentials)[0], 200)

    def test_06_concurrency(self):
        from experiments import race
        r=race(20);self.assertEqual((r['success'],r['conflict'],r['errors'],r['active_orders']),(1,19,0,1))

    def test_07_seat_expiration(self):
        for seat in (10, 11, 12, 13):
            self.assertEqual(self.req('/api/book',{'user':4,'screening':1,'seat':seat})[0],200)
        busy = {o['seat_id']:o['id'] for o in self.req('/api/orders?user=4')[1]}
        self.assertEqual(self.req('/api/order',{'id':busy[13],'user':4,'status':'paid'})[0],200)
        with app.connect() as c:
            c.execute("UPDATE orders SET created_at=datetime('now','-15 minutes') WHERE user_id=4")
        self.assertEqual(self.req('/api/order',{'id':busy[10],'user':4,'status':'paid'})[0],400)
        self.assertEqual(self.req('/api/book',{'user':5,'screening':1,'seat':10})[0],200)
        seats = {seat['id']:seat['order_id'] for seat in self.req('/api/seats?screening=1')[1]}
        self.assertIsNone(seats[11])
        self.assertEqual(seats[13],busy[13])
        with app.connect() as c:
            c.execute("UPDATE orders SET status='pending' WHERE id=?",(busy[12],))
        stop = threading.Event()
        worker = threading.Thread(target=app.sweep_expired,args=(stop,))
        worker.start()
        try:
            deadline = time.monotonic()+8
            while time.monotonic()<deadline:
                with app.connect() as c:
                    status = c.execute('SELECT status FROM orders WHERE id=?',(busy[12],)).fetchone()[0]
                if status=='cancelled':
                    break
                time.sleep(.1)
            self.assertEqual(status,'cancelled')
        finally:
            stop.set()
            worker.join()

    def test_08_admin_experiment(self):
        import experiments
        cookie = self.login()
        with tempfile.TemporaryDirectory() as directory, patch.object(experiments,'ROOT',Path(directory)):
            code, result = self.req('/api/experiment',{},cookie)
            self.assertEqual(code,200)
            self.assertEqual(len(result['queries']),18)
            self.assertEqual(result['races'][-1]['success'],1)
            self.assertEqual(result['races'][-1]['errors'],0)
            self.assertTrue((Path(directory)/'性能对比.csv').is_file())

class LanStartupTest(unittest.TestCase):
    def test_lan_booking(self):
        hostname, addresses = app.lan_hosts()
        if not addresses:
            self.skipTest('没有可测试的非回环 IPv4 地址')
        with tempfile.TemporaryDirectory() as directory:
            for name in ('app.py', 'demo_movies.py', 'schema.sql', 'index.html', 'student_login.html',
                         'admin.html', 'admin_login.html', 'cinema.css', 'demo-password.txt'):
                shutil.copy(app.ROOT/name, directory)
            shutil.copytree(app.ROOT/'posters', Path(directory)/'posters')
            command = [sys.executable, 'app.py']
            with subprocess.Popen([*command, '--port', '0'],
                                  cwd=directory, stdout=subprocess.PIPE, text=True,
                                  env={**os.environ, 'CINEMA_ADMIN_USER':'', 'CINEMA_ADMIN_PASSWORD':''}) as process:
                try:
                    local = process.stdout.readline().strip()
                    self.assertTrue(local.startswith('Student: http://127.0.0.1:'))
                    port = urllib.parse.urlsplit(local.split(' ', 1)[1]).port
                    base = f'http://{addresses[0]}:{port}'
                    client = urllib.request.build_opener(urllib.request.ProxyHandler({}))

                    cookies = {}

                    def request(path, data=None):
                        body = None if data is None else json.dumps(data).encode()
                        req = urllib.request.Request(base+path, body, headers={
                            'Origin':base, 'Content-Type':'application/json',
                            'Cookie':'; '.join(cookies.values())})
                        with client.open(req, timeout=5) as response:
                            cookie = response.headers.get('Set-Cookie')
                            if cookie:
                                pair = cookie.split(';', 1)[0]
                                cookies[pair.split('=', 1)[0]] = pair
                            return response.read()

                    self.assertIn(f'href="{base}/"', request('/').decode())
                    self.assertIn(f'href="{base}/admin"', request('/admin').decode())
                    self.assertTrue(request('/cinema.css'))
                    login = request('/api/admin/login', {'username':'admin', 'password':'123456'})
                    self.assertEqual(json.loads(login)['message'], '登录成功')
                    admin = request('/admin').decode()
                    self.assertIn('电影管理', admin)
                    self.assertIn(f'href="{base}/admin"', admin)
                    request('/api/student/register', {'username':'lan-student','password':'lan-test-password'})
                    student = request('/').decode()
                    self.assertIn('选片 · 购票', student)
                    self.assertIn(f'href="{base}/"', student)
                    order = json.loads(request('/api/book', {'user':1,'screening':1,'seats':[1,2]}))
                    self.assertEqual(len(order['ids']), 2)
                    self.assertEqual(order['amount'], 5000)
                    request('/api/order', {'user':1,'id':order['id'],'status':'paid'})
                    self.assertEqual([o['status'] for o in json.loads(request('/api/orders?user=1'))],
                                     ['paid', 'paid'])
                    request('/api/order', {'user':1,'id':order['id'],'status':'refunded'})
                    orders = {o['id']:o for o in json.loads(request('/api/orders?user=1'))}
                    self.assertEqual(orders[order['id']]['refund_amount'], 2500)
                    self.assertEqual(orders[order['ids'][1]]['status'], 'paid')
                    seats = json.loads(request('/api/seats?screening=1'))
                    self.assertIsNone(seats[0]['order_id'])
                    self.assertIsNotNone(seats[1]['order_id'])
                    print(f'LAN HTTP booking verified: {base}', flush=True)
                    try:
                        resolved = app.socket.gethostbyname_ex(hostname)[2]
                    except OSError:
                        resolved = []
                    if set(resolved).intersection(addresses):
                        with client.open(f'http://{hostname}:{port}/', timeout=5) as response:
                            self.assertIn(b'Campus Cinema', response.read())
                        print(f'LAN hostname verified: {hostname}', flush=True)
                finally:
                    process.terminate()


class BookingMigrationTest(unittest.TestCase):
    def test_legacy_orders_migrate_with_existing_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'legacy.db'
            schema = (app.ROOT/'schema.sql').read_text(encoding='utf-8')
            legacy = schema.split('CREATE INDEX IF NOT EXISTS idx_orders_booking')[0]
            legacy = legacy.replace(',username TEXT,password_salt BLOB,password_hash BLOB', '')
            legacy = legacy.replace('CREATE UNIQUE INDEX IF NOT EXISTS uq_users_username ON users(username);', '')
            legacy = legacy.replace(",'refunded'", '').replace(',booking_id INTEGER', '')
            with app.connect(path) as db:
                db.executescript(legacy)
                app.seed(db)
                db.execute('ALTER TABLE halls DROP COLUMN seat_count')
                db.execute("ALTER TABLE halls ADD COLUMN size TEXT NOT NULL DEFAULT 'medium' "
                           "CHECK(size IN ('small','medium','large'))")
                db.execute('DROP TABLE movie_posters')
                db.execute("""INSERT INTO orders(id,user_id,screening_id,hall_id,seat_id,status,amount)
                              VALUES (42,1,1,1,5,'paid',2500)""")
            app.init(path)
            app.init(path)
            with app.connect(path) as db:
                self.assertNotIn('size', {row['name'] for row in db.execute('PRAGMA table_info(halls)')})
                self.assertEqual(db.execute('SELECT COUNT(*) FROM seats WHERE hall_id=1').fetchone()[0], 60)
                self.assertEqual(db.execute('SELECT seat_count FROM halls WHERE id=1').fetchone()[0], 60)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM movie_posters').fetchone()[0], 0)
                app.change_order(db, 42, 1, 'refunded')
                self.assertEqual(tuple(db.execute('SELECT order_id,amount FROM refunds').fetchone()),
                                 (42, 2500))
                self.assertEqual(db.execute('PRAGMA foreign_key_check').fetchall(), [])
            self.assertEqual(len(app.book(1, 1, [5, 6], path)['ids']), 2)


if __name__=='__main__':unittest.main(verbosity=2)
