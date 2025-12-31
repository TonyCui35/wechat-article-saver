"""
微信公众号文章下载器 v4 - 干净版本
- 下载所有图片和视频到本地
- 生成干净、与原文格式一致的HTML文件
"""

import asyncio
import aiohttp
import re
import hashlib
from pathlib import Path
from playwright.async_api import async_playwright
from bs4 import BeautifulSoup, Comment
from urllib.parse import urlparse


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
    """彻底清理微信的杂乱元素，只保留正文内容"""
    
    # 1. 删除所有注释
    for comment in content.find_all(string=lambda text: isinstance(text, Comment)):
        comment.extract()
    
    # 2. 删除所有script和style标签
    for tag in content.find_all(['script', 'style', 'link', 'meta']):
        tag.decompose()
    
    # 3. 删除微信视频播放器的所有包装元素 (保留video标签本身)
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
            # 如果元素包含我们需要的video标签，先把video提出来
            videos = el.find_all('video')
            if videos:
                for video in videos:
                    # 保存video到父元素
                    el.insert_before(video.extract())
            el.decompose()
    
    # 4. 删除特定标签名
    for tag_name in ['svg', 'input', 'button', 'iframe']:
        for el in content.find_all(tag_name):
            el.decompose()
    
    # 5. 删除空的section和div (但保留有内容的)
    for tag in ['section', 'div', 'span', 'p']:
        for el in content.find_all(tag):
            # 如果元素没有任何文本内容也没有子元素(img, video)，则删除
            if not el.get_text(strip=True) and not el.find(['img', 'video']):
                el.decompose()
    
    # 6. 删除微信自定义组件
    for el in content.find_all(['mp-common-videosnap', 'mp-video-player', 'wx-video', 'mp-style-type']):
        el.decompose()
    
    # 7. 删除aria-hidden的元素
    for el in content.find_all(attrs={'aria-hidden': 'true'}):
        el.decompose()
    
    # 8. 删除display:none的元素
    for el in content.find_all(style=re.compile(r'display:\s*none', re.I)):
        el.decompose()
    
    # 9. 清理video标签的冗余属性
    for video in content.find_all('video'):
        # 只保留必要属性
        keep_attrs = ['src', 'controls', 'poster', 'preload', 'style']
        attrs_to_remove = [attr for attr in video.attrs if attr not in keep_attrs]
        for attr in attrs_to_remove:
            del video[attr]
        video['controls'] = 'controls'
        video['preload'] = 'metadata'
        video['style'] = 'width:100%;max-width:100%;height:auto;display:block;margin:20px auto;border-radius:8px;'
    
    # 10. 清理img标签
    for img in content.find_all('img'):
        # 删除data-开头的属性和其他不必要的属性
        keep_attrs = ['src', 'alt', 'style']
        attrs_to_remove = [attr for attr in img.attrs if attr not in keep_attrs]
        for attr in attrs_to_remove:
            del img[attr]
        img['style'] = 'max-width:100%;height:auto;display:block;margin:10px auto;'
    
    return content


async def download_wechat_article(article_url: str):
    print("=" * 50)
    print("微信公众号文章下载器 v4 (干净版)")
    print("=" * 50)
    
    video_url_map = {}
    
    async with async_playwright() as p:
        print("\n[1/4] 启动浏览器...")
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
                        print(f"    捕获视频: {vid[:15]}...")
        
        page.on("response", on_response)
        
        print("    加载页面...")
        await page.goto(article_url, wait_until="networkidle", timeout=60000)
        await page.wait_for_selector("#js_content", timeout=15000)
        
        title = await page.evaluate("""
            () => (document.querySelector('#activity-name') || {}).innerText || '微信文章'
        """)
        title = sanitize_filename(title.strip())
        print(f"    标题: {title}")
        
        print("\n[2/4] 触发视频加载...")
        
        # 滚动页面触发懒加载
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
        
        # 点击视频触发加载
        video_count = await page.evaluate("""
            () => {
                const videos = document.querySelectorAll('video, mp-common-videosnap');
                videos.forEach(v => { v.scrollIntoView(); v.click(); });
                return videos.length;
            }
        """)
        print(f"    发现 {video_count} 个视频")
        
        for i in range(video_count):
            await page.evaluate(f"""
                () => {{
                    const videos = document.querySelectorAll('video, mp-common-videosnap');
                    if (videos[{i}]) {{ videos[{i}].scrollIntoView(); videos[{i}].click(); }}
                }}
            """)
            await asyncio.sleep(1.5)
        
        await asyncio.sleep(2)
        
        # 获取视频顺序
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
        
        print(f"    有效视频: {len(ordered_videos)} 个")
        
        page_html = await page.content()
        await browser.close()
    
    # 创建目录
    print(f"\n[3/4] 创建目录: {title}")
    base_dir = Path(title)
    media_dir = base_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)
    
    # 解析HTML
    soup = BeautifulSoup(page_html, 'html.parser')
    content = soup.find(id="js_content")
    if not content:
        print("错误: 未找到文章内容")
        return
    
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
    
    print(f"    图片: {len(images)} 张, 视频: {len(ordered_videos)} 个")
    
    # 下载媒体
    print("\n[4/4] 下载媒体文件...")
    url_map = {}
    vid_map = {}
    
    async with aiohttp.ClientSession() as session:
        print(f"\n  📷 图片 ({len(images)}):")
        for i, url in enumerate(images):
            name = f"img_{i+1:02d}{get_ext(url)}"
            path = media_dir / name
            print(f"    [{i+1}/{len(images)}] {name}...", end=" ")
            if await download_file(session, url, path):
                url_map[url] = f"media/{name}"
                url_map[url.split('#')[0]] = f"media/{name}"
                print("✓")
            else:
                print("✗")
        
        print(f"\n  🎬 视频 ({len(ordered_videos)}):")
        for i, vdata in enumerate(ordered_videos):
            name = f"video_{i+1:02d}.mp4"
            path = media_dir / name
            print(f"    [{i+1}/{len(ordered_videos)}] {name}...", end=" ")
            if await download_file(session, vdata['url'], path, timeout=300):
                size_mb = path.stat().st_size / 1024 / 1024
                url_map[vdata['url']] = f"media/{name}"
                vid_map[vdata['vid']] = f"media/{name}"
                print(f"✓ ({size_mb:.1f}MB)")
            else:
                print("✗")
    
    # 生成干净的HTML
    print("\n  📝 生成HTML...")
    
    soup = BeautifulSoup(page_html, 'html.parser')
    content = soup.find(id="js_content")
    
    # 替换图片路径
    for img in content.find_all('img'):
        url = img.get('src') or img.get('data-src') or ''
        if url and 'data:image' not in url:
            if url.startswith('//'): url = 'https:' + url
            url_clean = url.replace('/640?', '/0?')
            local = url_map.get(url_clean) or url_map.get(url_clean.split('#')[0])
            if local:
                img['src'] = local
    
    # 替换视频路径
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
    
    # 彻底清理HTML
    content['style'] = "visibility:visible!important;opacity:1!important;"
    content = clean_html(soup, content)
    
    # 生成最终HTML - 保持微信原样式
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
            -webkit-font-smoothing: antialiased;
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
        #js_content {{
            word-wrap: break-word;
            overflow: hidden;
        }}
        #js_content p {{
            margin: 0 0 1em 0;
        }}
        #js_content section {{
            margin: 0;
        }}
        #js_content img {{
            max-width: 100% !important;
            height: auto !important;
            display: block;
            margin: 16px auto;
            border-radius: 4px;
        }}
        #js_content video {{
            width: 100%;
            max-width: 100%;
            height: auto;
            display: block;
            margin: 16px auto;
            border-radius: 8px;
            background: #000;
        }}
        #js_content a {{
            color: #576b95;
            text-decoration: none;
        }}
        #js_content strong {{
            font-weight: 600;
        }}
        .footer {{
            text-align: center;
            margin-top: 32px;
            padding-top: 16px;
            border-top: 1px solid #e5e5e5;
            color: #999;
            font-size: 14px;
        }}
        .footer a {{
            color: #576b95;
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
    
    img_count = len(list(media_dir.glob("img_*")))
    vid_count = len(list(media_dir.glob("video_*")))
    
    print("\n" + "=" * 50)
    print("✅ 下载完成!")
    print("=" * 50)
    print(f"📂 目录: {base_dir.absolute()}")
    print(f"📷 图片: {img_count} 张")
    print(f"🎬 视频: {vid_count} 个")
    print(f"\n👉 打开 {base_dir}/index.html 查看")
    
    return str(html_path)


if __name__ == "__main__":
    url = "https://mp.weixin.qq.com/s/tYmsmp6b171BleXUPQjRUA"
    asyncio.run(download_wechat_article(url))
