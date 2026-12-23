"""视觉工具：用 Playwright 无头浏览器「看」渲染出来的页面。

让 text-only 的 agent 也能「看见」自己的设计：渲染 HTML → 截图 + 提取视觉体检报告
（配色/字体/布局溢出/图片/尺寸），据此迭代审美。
"""
import base64
import os

from playwright.sync_api import sync_playwright

import config
import llm
import contracts


def _abs(target):
    if target.startswith(("http://", "https://")):
        return target
    return os.path.abspath(os.path.join(config.PROJECT_DIR, target))


def _load(page, target):
    if target.startswith(("http://", "https://")):
        page.goto(target, wait_until="networkidle", timeout=30000)
    else:
        page.goto("file:///" + _abs(target).replace("\\", "/"), wait_until="load", timeout=30000)


def screenshot_web(target, output="screenshot.png"):
    out = os.path.abspath(os.path.join(config.PROJECT_DIR, output))
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            page = b.new_page(viewport={"width": 1280, "height": 800})
            _load(page, target)
            page.screenshot(path=out, full_page=True)
            b.close()
    except Exception as e:  # noqa: BLE001
        return contracts.failure("render_error", f"渲染/截图失败：{e}", retryable=True,
                                 side_effect="project_write")
    return contracts.success(f"已截图保存到 {output}（可用图片查看器查看）", side_effect="project_write")


def visual_inspect(target):
    try:
        return _visual_inspect(target)
    except Exception as e:  # noqa: BLE001
        return contracts.failure("render_error", f"渲染/体检失败：{e}", retryable=True)


def _visual_inspect(target):
    with sync_playwright() as p:
        b = p.chromium.launch()
        page = b.new_page(viewport={"width": 1280, "height": 800})
        _load(page, target)
        report = page.evaluate("""() => {
            const colors = new Set(), fonts = new Set(), imgs = [];
            let overflow = [], elCount = 0;
            document.querySelectorAll('*').forEach(el => {
                elCount++;
                const cs = getComputedStyle(el);
                if (cs.color && cs.color !== 'rgba(0, 0, 0, 0)') colors.add(cs.color);
                if (cs.backgroundColor && cs.backgroundColor !== 'rgba(0, 0, 0, 0)') colors.add(cs.backgroundColor);
                if (cs.fontFamily) fonts.add(cs.fontFamily.split(',')[0].trim());
                const r = el.getBoundingClientRect();
                if (r.right > window.innerWidth + 1 || r.left < -1) {
                    const id = el.id ? '#' + el.id : '';
                    const cls = el.className && typeof el.className === 'string' ? '.' + el.className.split(' ')[0] : '';
                    overflow.push(el.tagName + id + cls);
                }
            });
            document.querySelectorAll('img').forEach(i => imgs.push(i.src ? i.src.slice(0, 70) : '(无 src)'));
            return {
                title: document.title,
                viewport: window.innerWidth + 'x' + window.innerHeight,
                scrollHeight: document.documentElement.scrollHeight,
                elementCount: elCount,
                textLength: document.body ? document.body.innerText.length : 0,
                colors: [...colors].slice(0, 30),
                fonts: [...fonts],
                images: imgs.slice(0, 10),
                overflowElements: [...new Set(overflow)].slice(0, 15),
            };
        }""")
        b.close()

    lines = []
    lines.append(f"标题：{report.get('title', '')}")
    lines.append(f"视口：{report.get('viewport', '')}　页面总高：{report.get('scrollHeight')}px")
    lines.append(f"元素数：{report.get('elementCount')}　文本量：{report.get('textLength')} 字符")
    lines.append(f"配色：{', '.join(report.get('colors', [])) or '（无）'}")
    lines.append(f"字体：{', '.join(report.get('fonts', [])) or '（无）'}")
    imgs = report.get("images", [])
    lines.append(f"图片({len(imgs)})：{'; '.join(imgs) if imgs else '无'}")
    ovf = report.get("overflowElements", [])
    lines.append("⚠️ 横向溢出元素：" + (", ".join(ovf) if ovf else "无（布局正常）"))
    return contracts.success("\n".join(lines), side_effect="read")


_vision_client = None


def _get_client():
    global _vision_client
    if _vision_client is None:
        _vision_client = llm.make_client()
    return _vision_client


def look_at_image(target, prompt="请详细描述这张图片：布局、配色、文字内容、排版，以及美观度如何、有没有明显问题。"):
    """真正「看」一张图片：把图片喂给读图专用模型（qwen3.8-27b），返回视觉描述。"""
    if target.startswith(("http://", "https://")):
        url = target
    else:
        path = os.path.abspath(os.path.join(config.PROJECT_DIR, target))
        if not os.path.isfile(path):
            return contracts.failure("image_not_found", f"图片不存在：{target}")
        ext = os.path.splitext(path)[1].lower()
        mime = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                "webp": "image/webp", "gif": "image/gif"}.get(ext, "image/png")
        with open(path, "rb") as f:
            url = f"data:{mime};base64," + base64.b64encode(f.read()).decode()
    try:
        for _attempt in range(2):  # 视觉模型偶发空响应，重试一次
            resp = _get_client().chat.completions.create(
                model=config.DEEPSEEK_VISION_MODEL,  # qwen3.8-27b 读图专用
                messages=[{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": url}},
                ]}],
                max_tokens=600,
            )
            desc = (resp.choices[0].message.content or "").strip()
            if desc:
                return contracts.success(desc, side_effect="read")
        return contracts.failure("vision_empty", "视觉模型本次未返回描述，请重试 browser_see",
                                 retryable=True)
    except Exception as e:  # noqa: BLE001
        return contracts.failure("vision_error", f"看图失败：{e}", retryable=True)


HANDLERS = {
    "screenshot_web": screenshot_web,
    "visual_inspect": visual_inspect,
    "look_at_image": look_at_image,
}
