"""Offline catalog for the classroom demo and its one-time catalog replacement."""
from datetime import date, timedelta
from pathlib import Path

POSTERS = Path(__file__).resolve().parent / 'posters'
# Poster artwork sourced from The Movie Database (TMDB).
MOVIES = [
    ('shawshank', '肖申克的救赎', 142, '剧情', '一名银行家入狱后，与狱友建立友谊，并设法争取自由。'),
    ('godfather', '教父', 175, '犯罪', '黑手党家族遭遇危机，原本置身事外的迈克尔逐渐接过家族事业。'),
    ('dark-knight', '蝙蝠侠：黑暗骑士', 152, '动作', '蝙蝠侠与警方对抗小丑，哥谭市面临一连串道德考验。'),
    ('inception', '盗梦空间', 148, '科幻', '一支团队潜入多层梦境，尝试在目标的潜意识中植入一个念头。'),
    ('interstellar', '星际穿越', 169, '科幻', '地球环境恶化后，一组宇航员穿越虫洞寻找人类的新家园。'),
    ('forrest-gump', '阿甘正传', 142, '剧情', '阿甘讲述自己的人生，以及他与童年好友珍妮之间的故事。'),
    ('pulp-fiction', '低俗小说', 154, '犯罪', '两名杀手、一位拳手和一对劫匪的故事在洛杉矶交错。'),
    ('fight-club', '搏击俱乐部', 139, '剧情', '一位失眠的上班族与陌生人创办地下搏击俱乐部，事情逐渐失控。'),
    ('matrix', '黑客帝国', 136, '科幻', '程序员尼奥发现日常世界的真相，并加入反抗者。'),
    ('spirited-away', '千与千寻', 125, '动画', '千寻误入神灵世界，在汤屋工作并寻找救回父母的方法。'),
    ('parasite', '寄生虫', 132, '惊悚', '一家人以不同身份进入富裕家庭工作，两个家庭的秘密逐渐浮出水面。'),
    ('whiplash', '爆裂鼓手', 107, '音乐', '一名爵士鼓学生在严苛导师手下追求卓越，面临身心压力。'),
    ('gladiator', '角斗士', 155, '历史', '遭到背叛的罗马将军成为角斗士，试图为家人复仇。'),
    ('lion-king', '狮子王', 88, '动画', '幼狮辛巴流亡后长大成人，最终返回荣耀国面对自己的过去。'),
    ('truman-show', '楚门的世界', 103, '剧情', '楚门开始怀疑自己的生活，发现熟悉的小镇隐藏着一个巨大秘密。'),
    ('toy-story', '玩具总动员', 81, '动画', '新玩具巴斯光年到来后，牛仔胡迪学会与他合作回到主人身边。'),
    ('up', '飞屋环游记', 96, '动画', '老人卡尔用气球带着房子飞往南美，与意外同行的小男孩踏上旅程。'),
    ('wall-e', '机器人总动员', 98, '动画', '清洁机器人瓦力遇见伊娃，跟随她飞向太空。'),
    ('coco', '寻梦环游记', 105, '动画', '热爱音乐的米格在亡灵世界追寻梦想，并揭开家族往事。'),
    ('ratatouille', '美食总动员', 111, '动画', '热爱烹饪的小老鼠雷米和厨房帮工搭档，在巴黎餐厅实现厨师梦想。'),
]
LEGACY_TITLES = ('星际来信', '夏日慢镜头', '山海之间')


def add_demo_movies(db):
    movies = []
    for poster, title, duration, genre, description in MOVIES:
        existing = db.execute('SELECT id FROM movies WHERE title=? ORDER BY id LIMIT 1',
                              (title,)).fetchone()
        if existing:
            movies.append(existing[0])
            continue
        image = (POSTERS / f'{poster}.jpg').read_bytes()
        movie_id = db.execute(
            'INSERT INTO movies(title,duration,genre,description) VALUES (?,?,?,?)',
            (title, duration, genre, description),
        ).lastrowid
        db.execute('INSERT INTO movie_posters VALUES (?,?,?)', (movie_id, 'image/jpeg', image))
        movies.append(movie_id)
    return movies


def schedule_demo_movies(db, movie_ids):
    day = date.today() + timedelta(days=1)
    hall = db.execute('SELECT id FROM halls ORDER BY id LIMIT 1').fetchone()[0]
    for movie_id in movie_ids:
        if db.execute('SELECT 1 FROM screenings WHERE movie_id=?', (movie_id,)).fetchone():
            continue
        starts = f'{day.isoformat()} 19:00'
        while db.execute('SELECT 1 FROM screenings WHERE hall_id=? AND starts_at=?',
                         (hall, starts)).fetchone():
            day += timedelta(days=1)
            starts = f'{day.isoformat()} 19:00'
        db.execute('INSERT INTO screenings(movie_id,hall_id,starts_at,price) VALUES (?,?,?,?)',
                   (movie_id, hall, starts, 2500))
        day += timedelta(days=1)


def replace_legacy_movies(db):
    screenings = 'SELECT id FROM screenings WHERE movie_id IN (SELECT id FROM movies WHERE title IN (?,?,?))'
    orders = f'SELECT id FROM orders WHERE screening_id IN ({screenings})'
    db.execute(f'DELETE FROM refunds WHERE order_id IN ({orders})', LEGACY_TITLES)
    order_count = db.execute(f'DELETE FROM orders WHERE screening_id IN ({screenings})',
                             LEGACY_TITLES).rowcount
    db.execute(f'DELETE FROM screenings WHERE id IN ({screenings})', LEGACY_TITLES)
    movie_count = db.execute('DELETE FROM movies WHERE title IN (?,?,?)', LEGACY_TITLES).rowcount
    schedule_demo_movies(db, add_demo_movies(db))
    return movie_count, order_count
