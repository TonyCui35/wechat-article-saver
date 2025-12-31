"""
微信公众号文章下载器 - Web 版本
Flask 后端 + 下载核心
"""

import asyncio
import aiohttp
import re
import hashlib
import sqlite3
import os
import shutil
import zipfile
from datetime import datetime
from pathlib import Path
from flask import Flask, request, jsonify, render_template, send_file, send_from_directory
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup, Comment
from urllib.parse import urlparse
from threading import Thread

app = Flask(__name__)

# 配置
DATA_DIR = Path(os.environ.get('DATA_DIR', './data'))
ARTICLES_DIR = DATA_DIR / 'articles'
DB_PATH = DATA_DIR / 'articles.db'

# 确保目录存在
DATA_DIR.mkdir(exist_ok=True)
ARTICLES_DIR.mkdir(exist_ok=True)


# ================== 数据库 ==================

def init_db():
    """初始化数据库"""
    conn = sqlite3.connect(str(DB_PATH))
    conn.execute('''
        CREATE TABLE IF NOT EXISTS articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            folder TEXT NOT NULL,
            created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
            image_count INTEGER DEFAULT 0,
            video_count INTEGER DEFAULT 0,
            status TEXT DEFAULT 'pending'
        )
    ''')
    conn.commit()
    conn.close()


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


# ================== 下载核心 ==================

def sanitize_filename(name: str, max_length: int = 50) -> str:
    name = re.sub(r'[<>:"/\\|?*\n\r\t]', '', name)
    return name[:max_length].strip() or "article"


def get_ext(url: str) -> str:
    path = urlparse(url).path.lower()
    if '.mp4' in path: return '.mp4'
    if '.gif' in path: return '.gif'
    if '.png' in path: return '.png'
    return '.jpg'


async def download_file(session, url, path, timeout=120):
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
            "Referer": "https://mp.weixin.qq.com/",
        }
        async with session.get(url, headers=headers, timeout=aiohttp.ClientTimeout(total=timeout)) as r:
            if r.status == 200:
                path.write_bytes(await r.read())
                return True
    except:
        pass
    return False


def clean_html(soup, content):
    """清理微信的杂乱元素"""
    for comment in content.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    
    for tag in content.find_all(['script', 'style', 'link', 'meta']):
        tag.decompose()
    
    junk_classes = [
        'feed-wrapper', 'video_tail_module', 'video_screen_half', 'account_info_wrp',
        'btn_account_subscription', 'opr_wrp', 'have_expand', 'ad_area', 
        'wx_bottom_modal_wrp', 'weui-half-screen-dialog', 'wx_bottom_modal',
        'video_full-screen__head', 'infinity-list__wrapper', 'mp-video-player',
        'js_mpvedio', 'page_video_wrapper', 'js_page_video', 'page_video',
        'border_filler', 'js_video_fullscreen_profile', 'js_share_btn_contain',
        'wrp_loading', 'poster_cover', 'full_screen_opr', 'wx_video_play_opr',
        'mid_play_box', 'video_length', 'wx_video_flow_wrap', 'fast_pre_next',
        'wx_video_progress_msg', 'video_fullscreen_mask', 'video_screen_mode_switch',
        'wx_video_pause_full_mod', 'js_control', 'video_opr', 'js-toast',
        'video_quick_play_context', 'js_sub_setting', 'video_full-screen__footer',
        'js_inner', 'video_poster', 'video_mask', 'video_poster__info',
        'video_profile_area', 'video_profile_wrp', 'video_sns_context',
        'like_comment_wrp', 'weui-mask', 'weui-toast', 'fullscreen-screenshot__layer',
        'interact_video', 'bottom_bar', 'inter_opr', 'appmsg_video',
        'add_bg_color', 'video_iframe', 'player_relate_video_dialog'
    ]
    
    for class_name in junk_classes:
        for el in content.find_all(class_=re.compile(class_name)):
            videos = el.find_all('video')
            if videos:
                for video in videos:
                    el.insert_before(video.extract())
            el.decompose()
    
    for tag_name in ['svg', 'input', 'button', 'iframe']:
        for el in content.find_all(tag_name):
            el.decompose()
    
    for tag in ['section', 'div', 'span', 'p']:
        for el in content.find_all(tag):
            if not el.get_text(strip=True) and not el.find(['img', 'video']):
                el.decompose()
    
    for el in content.find_all(['mp-common-videosnap', 'mp-video-player', 'wx-video']):
        el.decompose()
    
    for el in content.find_all(attrs={'aria-hidden': 'true'}):
        el.decompose()
    
    for el in content.find_all(style=re.compile(r'display:\s*none', re.I)):
        el.decompose()
    
    for video in content.find_all('video'):
        keep_attrs = ['src', 'controls', 'poster', 'preload', 'style']
        attrs_to_remove = [attr for attr in video.attrs if attr not in keep_attrs]
        for attr in attrs_to_remove:
            del video[attr]
        video['controls'] = 'controls'
        video['preload'] = 'metadata'
        video['style'] = 'width:100%;max-width:100%;height:auto;display:block;margin:20px auto;border-radius:8px;'
    
    for img in content.find_all('img'):
        keep_attrs = ['src', 'alt', 'style']
        attrs_to_remove = [attr for attr in img.attrs if attr not in keep_attrs]
        for attr in attrs_to_remove:
            del img[attr]
        img['style'] = 'max-width:100%;height:auto;display:block;margin:10px auto;'
    
    return content


async def download_article(article_url: str, article_id: int):
    """下载文章核心逻辑"""
    conn = get_db()
    
    try:
        video_url_map = {}
        
        async with async_playwright() as p:
            browser = await p.chromium.launch(headless=True)
            context = await browser.new_context(
                user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
                viewport={"width": 390, "height": 844},
            )
            page = await context.new_page()
            
            def on_response(response):
                url = response.url
                if 'mpvideo.qpic.cn' in url and '.mp4' in url:
                    match = re.search(r'/([a-z0-9]+)\.f\d+\.mp4', url)
                    if match:
                        vid = match.group(1)
                        if vid not in video_url_map:
                            video_url_map[vid] = url
            
            page.on("response", on_response)
            
            await page.goto(article_url, wait_until="networkidle", timeout=60000)
            await page.wait_for_selector("#js_content", timeout=15000)
            
            title = await page.evaluate("""
                () => (document.querySelector('#activity-name') || {}).innerText || '微信文章'
            """)
            title = sanitize_filename(title.strip())
            
            # 滚动和点击视频
            await page.evaluate("""
                async () => {
                    for (let i = 0; i < document.body.scrollHeight; i += 400) {
                        window.scrollTo(0, i);
                        await new Promise(r => setTimeout(r, 200));
                    }
                    window.scrollTo(0, 0);
                }
            """)
            await asyncio.sleep(1)
            
            video_count = await page.evaluate("""
                () => {
                    const videos = document.querySelectorAll('video, mp-common-videosnap');
                    videos.forEach(v => { v.scrollIntoView(); v.click(); });
                    return videos.length;
                }
            """)
            
            for i in range(video_count):
                await page.evaluate(f"""
                    () => {{
                        const videos = document.querySelectorAll('video, mp-common-videosnap');
                        if (videos[{i}]) {{ videos[{i}].scrollIntoView(); videos[{i}].click(); }}
                    }}
                """)
                await asyncio.sleep(1.5)
            
            await asyncio.sleep(2)
            
            video_order = await page.evaluate("""
                () => {
                    const result = [];
                    document.querySelectorAll('video').forEach(v => {
                        const src = v.src || '';
                        const match = src.match(/\\/([a-z0-9]+)\\.f\\d+\\.mp4/);
                        if (match) result.push(match[1]);
                    });
                    return result;
                }
            """)
            
            ordered_videos = []
            for vid in video_order:
                if vid in video_url_map:
                    ordered_videos.append({'vid': vid, 'url': video_url_map[vid]})
            
            if not ordered_videos and video_url_map:
                for vid, url in video_url_map.items():
                    ordered_videos.append({'vid': vid, 'url': url})
            
            page_html = await page.content()
            await browser.close()
        
        # 创建目录
        folder_name = f"{article_id}_{title}"
        base_dir = ARTICLES_DIR / folder_name
        media_dir = base_dir / "media"
        media_dir.mkdir(parents=True, exist_ok=True)
        
        # 解析HTML
        soup = BeautifulSoup(page_html, 'html.parser')
        content = soup.find(id="js_content")
        
        # 收集图片
        images = []
        seen = set()
        for img in content.find_all('img'):
            url = img.get('src') or img.get('data-src') or ''
            if url and 'data:image' not in url:
                if url.startswith('//'): url = 'https:' + url
                url = url.replace('/640?', '/0?')
                key = url.split('?')[0]
                if key not in seen:
                    seen.add(key)
                    images.append(url)
        
        # 下载媒体
        url_map = {}
        vid_map = {}
        
        async with aiohttp.ClientSession() as session:
            for i, url in enumerate(images):
                name = f"img_{i+1:02d}{get_ext(url)}"
                path = media_dir / name
                if await download_file(session, url, path):
                    url_map[url] = f"media/{name}"
                    url_map[url.split('#')[0]] = f"media/{name}"
            
            for i, vdata in enumerate(ordered_videos):
                name = f"video_{i+1:02d}.mp4"
                path = media_dir / name
                if await download_file(session, vdata['url'], path, timeout=300):
                    url_map[vdata['url']] = f"media/{name}"
                    vid_map[vdata['vid']] = f"media/{name}"
        
        # 生成HTML
        soup = BeautifulSoup(page_html, 'html.parser')
        content = soup.find(id="js_content")
        
        for img in content.find_all('img'):
            url = img.get('src') or img.get('data-src') or ''
            if url and 'data:image' not in url:
                if url.startswith('//'): url = 'https:' + url
                url_clean = url.replace('/640?', '/0?')
                local = url_map.get(url_clean) or url_map.get(url_clean.split('#')[0])
                if local:
                    img['src'] = local
        
        video_idx = 0
        for video in content.find_all('video'):
            src = video.get('src', '')
            match = re.search(r'/([a-z0-9]+)\.f\d+\.mp4', src)
            
            if match and match.group(1) in vid_map:
                video['src'] = vid_map[match.group(1)]
            elif video_idx < len(ordered_videos):
                vid = ordered_videos[video_idx]['vid']
                if vid in vid_map:
                    video['src'] = vid_map[vid]
                video_idx += 1
        
        content['style'] = "visibility:visible!important;opacity:1!important;"
        content = clean_html(soup, content)
        
        html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>{title}</title>
    <style>
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Helvetica Neue", "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei UI", "Microsoft YaHei", Arial, sans-serif;
            font-size: 17px;
            line-height: 1.6;
            color: rgba(0, 0, 0, 0.9);
            background-color: #fff;
        }}
        .container {{
            max-width: 677px;
            margin: 0 auto;
            padding: 24px 16px;
        }}
        .title {{
            font-size: 22px;
            font-weight: 600;
            line-height: 1.4;
            margin-bottom: 24px;
            text-align: center;
        }}
        #js_content {{ word-wrap: break-word; overflow: hidden; }}
        #js_content p {{ margin: 0 0 1em 0; }}
        #js_content img {{ max-width: 100% !important; height: auto !important; display: block; margin: 16px auto; border-radius: 4px; }}
        #js_content video {{ width: 100%; max-width: 100%; height: auto; display: block; margin: 16px auto; border-radius: 8px; background: #000; }}
        #js_content a {{ color: #576b95; text-decoration: none; }}
        .footer {{
            text-align: center;
            margin-top: 32px;
            padding-top: 16px;
            border-top: 1px solid #e5e5e5;
            color: #999;
            font-size: 14px;
        }}
    </style>
</head>
<body>
    <div class="container">
        <h1 class="title">{title}</h1>
        {str(content)}
        <div class="footer">
            <p>本文章已离线保存</p>
            <p><a href="{article_url}">查看原文</a></p>
        </div>
    </div>
</body>
</html>"""
        
        html_path = base_dir / "index.html"
        html_path.write_text(html, encoding='utf-8')
        
        # 更新数据库
        img_count = len(list(media_dir.glob("img_*")))
        vid_count = len(list(media_dir.glob("video_*")))
        
        conn.execute(
            "UPDATE articles SET title=?, folder=?, image_count=?, video_count=?, status='done' WHERE id=?",
            (title, folder_name, img_count, vid_count, article_id)
        )
        conn.commit()
        
    except Exception as e:
        conn.execute("UPDATE articles SET status='error' WHERE id=?", (article_id,))
        conn.commit()
        raise e
    finally:
        conn.close()


def run_download_task(url: str, article_id: int):
    """在新线程中运行异步下载任务"""
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(download_article(url, article_id))
    finally:
        loop.close()


# ================== API 路由 ==================

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/download', methods=['POST'])
def api_download():
    """提交下载任务"""
    data = request.get_json()
    url = data.get('url', '').strip()
    
    if not url or 'mp.weixin.qq.com' not in url:
        return jsonify({'error': '请输入有效的微信公众号文章链接'}), 400
    
    conn = get_db()
    cursor = conn.execute(
        "INSERT INTO articles (title, url, folder, status) VALUES (?, ?, ?, ?)",
        ('下载中...', url, '', 'pending')
    )
    article_id = cursor.lastrowid
    conn.commit()
    conn.close()
    
    # 启动后台下载
    thread = Thread(target=run_download_task, args=(url, article_id))
    thread.start()
    
    return jsonify({'id': article_id, 'message': '下载任务已开始'})


@app.route('/api/articles')
def api_articles():
    """获取文章列表"""
    conn = get_db()
    articles = conn.execute(
        "SELECT * FROM articles ORDER BY created_at DESC"
    ).fetchall()
    conn.close()
    
    return jsonify([dict(a) for a in articles])


@app.route('/api/articles/<int:article_id>', methods=['DELETE'])
def api_delete(article_id):
    """删除文章"""
    conn = get_db()
    article = conn.execute("SELECT folder FROM articles WHERE id=?", (article_id,)).fetchone()
    
    if article and article['folder']:
        folder_path = ARTICLES_DIR / article['folder']
        if folder_path.exists():
            shutil.rmtree(folder_path)
    
    conn.execute("DELETE FROM articles WHERE id=?", (article_id,))
    conn.commit()
    conn.close()
    
    return jsonify({'message': '已删除'})


@app.route('/articles/<int:article_id>/')
def view_article(article_id):
    """查看文章"""
    conn = get_db()
    article = conn.execute("SELECT folder FROM articles WHERE id=?", (article_id,)).fetchone()
    conn.close()
    
    if article and article['folder']:
        return send_from_directory(ARTICLES_DIR / article['folder'], 'index.html')
    return "文章不存在", 404


@app.route('/articles/<int:article_id>/media/<path:filename>')
def serve_media(article_id, filename):
    """提供媒体文件"""
    conn = get_db()
    article = conn.execute("SELECT folder FROM articles WHERE id=?", (article_id,)).fetchone()
    conn.close()
    
    if article and article['folder']:
        return send_from_directory(ARTICLES_DIR / article['folder'] / 'media', filename)
    return "文件不存在", 404


@app.route('/articles/<int:article_id>/download')
def download_zip(article_id):
    """下载文章 ZIP"""
    conn = get_db()
    article = conn.execute("SELECT folder, title FROM articles WHERE id=?", (article_id,)).fetchone()
    conn.close()
    
    if not article or not article['folder']:
        return "文章不存在", 404
    
    folder_path = ARTICLES_DIR / article['folder']
    zip_path = DATA_DIR / f"{article['title']}.zip"
    
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for file in folder_path.rglob('*'):
            if file.is_file():
                zf.write(file, file.relative_to(folder_path))
    
    return send_file(zip_path, as_attachment=True, download_name=f"{article['title']}.zip")


# ================== 启动 ==================

if __name__ == '__main__':
    init_db()
    app.run(host='0.0.0.0', port=5000, debug=True)
