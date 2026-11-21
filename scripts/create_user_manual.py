from __future__ import annotations

from pathlib import Path

from docx import Document
from docx.enum.section import WD_SECTION
from docx.enum.table import WD_CELL_VERTICAL_ALIGNMENT, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_BREAK
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Inches, Pt, RGBColor


ROOT = Path(__file__).resolve().parents[1]
OUTPUT = ROOT / "dist" / "manual" / "XDownloader 用户使用手册.docx"
APP_ICON = ROOT / "client" / "Apps" / "XDownloaderMac" / "Assets.xcassets" / "AppIcon.appiconset" / "icon_512x512.png"

BLUE = RGBColor(46, 116, 181)
DARK_BLUE = RGBColor(31, 77, 120)
TEXT = RGBColor(38, 38, 38)
MUTED = RGBColor(100, 100, 100)
LIGHT_BLUE = "E8EEF5"
LIGHT_GRAY = "F2F4F7"
LIGHT_YELLOW = "FFF4CE"
LIGHT_RED = "FDECEC"
GREEN = RGBColor(39, 124, 69)


def set_cell_fill(cell, color: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    shd = tc_pr.find(qn("w:shd"))
    if shd is None:
        shd = OxmlElement("w:shd")
        tc_pr.append(shd)
    shd.set(qn("w:fill"), color)


def set_cell_margins(cell, top: int = 100, start: int = 120, bottom: int = 100, end: int = 120) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    tc_mar = tc_pr.first_child_found_in("w:tcMar")
    if tc_mar is None:
        tc_mar = OxmlElement("w:tcMar")
        tc_pr.append(tc_mar)
    for margin, value in (("top", top), ("start", start), ("bottom", bottom), ("end", end)):
        node = tc_mar.find(qn(f"w:{margin}"))
        if node is None:
            node = OxmlElement(f"w:{margin}")
            tc_mar.append(node)
        node.set(qn("w:w"), str(value))
        node.set(qn("w:type"), "dxa")


def set_table_widths(table, widths_dxa: list[int], indent_dxa: int = 120) -> None:
    table.autofit = False
    tbl_pr = table._tbl.tblPr
    tbl_w = tbl_pr.first_child_found_in("w:tblW")
    if tbl_w is None:
        tbl_w = OxmlElement("w:tblW")
        tbl_pr.append(tbl_w)
    tbl_w.set(qn("w:w"), str(sum(widths_dxa)))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_ind = tbl_pr.first_child_found_in("w:tblInd")
    if tbl_ind is None:
        tbl_ind = OxmlElement("w:tblInd")
        tbl_pr.append(tbl_ind)
    tbl_ind.set(qn("w:w"), str(indent_dxa))
    tbl_ind.set(qn("w:type"), "dxa")
    grid = table._tbl.tblGrid
    for child in list(grid):
        grid.remove(child)
    for width in widths_dxa:
        col = OxmlElement("w:gridCol")
        col.set(qn("w:w"), str(width))
        grid.append(col)
    for row in table.rows:
        for index, cell in enumerate(row.cells):
            width = widths_dxa[index]
            tc_w = cell._tc.get_or_add_tcPr().first_child_found_in("w:tcW")
            if tc_w is None:
                tc_w = OxmlElement("w:tcW")
                cell._tc.get_or_add_tcPr().append(tc_w)
            tc_w.set(qn("w:w"), str(width))
            tc_w.set(qn("w:type"), "dxa")
            set_cell_margins(cell)
            cell.vertical_alignment = WD_CELL_VERTICAL_ALIGNMENT.CENTER


def set_run_font(run, size: float | None = None, bold: bool | None = None, color: RGBColor | None = None) -> None:
    run.font.name = "Arial Unicode MS"
    fonts = run._element.get_or_add_rPr().get_or_add_rFonts()
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        fonts.set(qn(f"w:{key}"), "Arial Unicode MS")
    if size is not None:
        run.font.size = Pt(size)
    if bold is not None:
        run.bold = bold
    if color is not None:
        run.font.color.rgb = color


def style_document(doc: Document) -> None:
    section = doc.sections[0]
    section.page_width = Inches(8.5)
    section.page_height = Inches(11)
    section.top_margin = Inches(1)
    section.bottom_margin = Inches(1)
    section.left_margin = Inches(1)
    section.right_margin = Inches(1)
    section.header_distance = Inches(0.492)
    section.footer_distance = Inches(0.492)

    normal = doc.styles["Normal"]
    normal.font.name = "Arial Unicode MS"
    for key in ("ascii", "hAnsi", "eastAsia", "cs"):
        normal._element.rPr.rFonts.set(qn(f"w:{key}"), "Arial Unicode MS")
    normal.font.size = Pt(11)
    normal.font.color.rgb = TEXT
    normal.paragraph_format.space_before = Pt(0)
    normal.paragraph_format.space_after = Pt(6)
    normal.paragraph_format.line_spacing = 1.25

    heading_tokens = {
        "Heading 1": (16, BLUE, 18, 10),
        "Heading 2": (13, BLUE, 14, 7),
        "Heading 3": (12, DARK_BLUE, 10, 5),
    }
    for style_name, (size, color, before, after) in heading_tokens.items():
        style = doc.styles[style_name]
        style.font.name = "Arial Unicode MS"
        for key in ("ascii", "hAnsi", "eastAsia", "cs"):
            style._element.rPr.rFonts.set(qn(f"w:{key}"), "Arial Unicode MS")
        style.font.size = Pt(size)
        style.font.bold = True
        style.font.color.rgb = color
        style.paragraph_format.space_before = Pt(before)
        style.paragraph_format.space_after = Pt(after)
        style.paragraph_format.keep_with_next = True

    for style_name in ("List Bullet", "List Number"):
        style = doc.styles[style_name]
        style.font.name = "Arial Unicode MS"
        for key in ("ascii", "hAnsi", "eastAsia", "cs"):
            style._element.rPr.rFonts.set(qn(f"w:{key}"), "Arial Unicode MS")
        style.font.size = Pt(11)
        style.paragraph_format.left_indent = Inches(0.375)
        style.paragraph_format.first_line_indent = Inches(-0.188)
        style.paragraph_format.space_after = Pt(4)
        style.paragraph_format.line_spacing = 1.25


def add_page_number(paragraph) -> None:
    paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    run = paragraph.add_run("第 ")
    set_run_font(run, 9, color=MUTED)
    fld_char1 = OxmlElement("w:fldChar")
    fld_char1.set(qn("w:fldCharType"), "begin")
    instr_text = OxmlElement("w:instrText")
    instr_text.set(qn("xml:space"), "preserve")
    instr_text.text = "PAGE"
    fld_char2 = OxmlElement("w:fldChar")
    fld_char2.set(qn("w:fldCharType"), "end")
    run._r.extend((fld_char1, instr_text, fld_char2))
    tail = paragraph.add_run(" 页")
    set_run_font(tail, 9, color=MUTED)


def set_header_footer(doc: Document) -> None:
    for section in doc.sections:
        header = section.header.paragraphs[0]
        header.text = "XDownloader 用户使用手册"
        header.alignment = WD_ALIGN_PARAGRAPH.LEFT
        header.paragraph_format.space_after = Pt(0)
        set_run_font(header.runs[0], 9, color=MUTED)
        footer = section.footer.paragraphs[0]
        footer.clear()
        add_page_number(footer)


def add_title(doc: Document, text: str, subtitle: str | None = None) -> None:
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_after = Pt(8)
    run = p.add_run(text)
    set_run_font(run, 28, True, DARK_BLUE)
    if subtitle:
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_after = Pt(24)
        run = p.add_run(subtitle)
        set_run_font(run, 14, color=MUTED)


def add_callout(doc: Document, title: str, body: str, fill: str = LIGHT_BLUE, title_color: RGBColor = DARK_BLUE) -> None:
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    set_table_widths(table, [9360])
    tr_pr = table.rows[0]._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))
    cell = table.cell(0, 0)
    set_cell_fill(cell, fill)
    p = cell.paragraphs[0]
    p.paragraph_format.space_after = Pt(2)
    run = p.add_run(title)
    set_run_font(run, 11, True, title_color)
    p = cell.add_paragraph()
    p.paragraph_format.space_after = Pt(0)
    run = p.add_run(body)
    set_run_font(run, 10.5, color=TEXT)
    after = doc.add_paragraph()
    after.paragraph_format.space_after = Pt(2)


def new_numbering_id(doc: Document) -> int:
    numbering = doc.part.numbering_part.element
    num_ids = [int(node.get(qn("w:numId"))) for node in numbering.findall(qn("w:num"))]
    new_num_id = max(num_ids, default=0) + 1
    list_style = doc.styles["List Number"]
    base_num_id = int(list_style._element.pPr.numPr.numId.val)
    base_num = next(node for node in numbering.findall(qn("w:num")) if int(node.get(qn("w:numId"))) == base_num_id)
    abstract_num_id = base_num.find(qn("w:abstractNumId")).get(qn("w:val"))

    num = OxmlElement("w:num")
    num.set(qn("w:numId"), str(new_num_id))
    abstract = OxmlElement("w:abstractNumId")
    abstract.set(qn("w:val"), abstract_num_id)
    num.append(abstract)
    override = OxmlElement("w:lvlOverride")
    override.set(qn("w:ilvl"), "0")
    start = OxmlElement("w:startOverride")
    start.set(qn("w:val"), "1")
    override.append(start)
    num.append(override)
    numbering.append(num)
    return new_num_id


def apply_numbering(paragraph, num_id: int) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    num_pr = p_pr.get_or_add_numPr()
    ilvl = num_pr.get_or_add_ilvl()
    ilvl.set(qn("w:val"), "0")
    num = num_pr.get_or_add_numId()
    num.set(qn("w:val"), str(num_id))


def add_steps(doc: Document, steps: list[tuple[str, str]]) -> None:
    num_id = new_numbering_id(doc)
    for title, detail in steps:
        p = doc.add_paragraph(style="List Number")
        apply_numbering(p, num_id)
        p.paragraph_format.keep_with_next = True
        run = p.add_run(title)
        set_run_font(run, 11, True, TEXT)
        p = doc.add_paragraph(detail)
        p.paragraph_format.left_indent = Inches(0.375)
        p.paragraph_format.space_after = Pt(7)


def add_bullets(doc: Document, items: list[str]) -> None:
    for item in items:
        p = doc.add_paragraph(item, style="List Bullet")
        p.paragraph_format.keep_together = True


def add_status_table(doc: Document, rows: list[tuple[str, str, str]]) -> None:
    table = doc.add_table(rows=1, cols=3)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.LEFT
    headers = ("看到的状态", "是什么意思", "你可以怎么做")
    for index, text in enumerate(headers):
        cell = table.rows[0].cells[index]
        set_cell_fill(cell, LIGHT_BLUE)
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        run = p.add_run(text)
        set_run_font(run, 10.5, True, DARK_BLUE)
    for status, meaning, action in rows:
        cells = table.add_row().cells
        for index, text in enumerate((status, meaning, action)):
            p = cells[index].paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER if index == 0 else WD_ALIGN_PARAGRAPH.LEFT
            run = p.add_run(text)
            set_run_font(run, 10.2, bold=index == 0, color=TEXT)
    set_table_widths(table, [1800, 3000, 4560])


def add_page_break(doc: Document) -> None:
    doc.add_paragraph().add_run().add_break(WD_BREAK.PAGE)


def build_manual() -> None:
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    doc = Document()
    style_document(doc)

    # Cover
    doc.add_paragraph().paragraph_format.space_after = Pt(50)
    if APP_ICON.exists():
        p = doc.add_paragraph()
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.add_run().add_picture(str(APP_ICON), width=Inches(1.35))
        p.paragraph_format.space_after = Pt(18)
    add_title(doc, "XDownloader 用户使用手册", "不会电脑也能照着用的 Mac 版操作说明")
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.paragraph_format.space_before = Pt(20)
    run = p.add_run("适用版本：macOS 版 0.1.0")
    set_run_font(run, 11, True, BLUE)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = p.add_run("更新日期：2026 年 7 月")
    set_run_font(run, 10, color=MUTED)
    doc.add_paragraph().paragraph_format.space_after = Pt(56)
    add_callout(doc, "先记住一件事", "下载完成的文件默认放在“下载/XDownloader”文件夹里。普通视频会直接放到 Videos 文件夹；公众号文章会单独分文件夹保存。")

    add_page_break(doc)
    doc.add_heading("1. 安装和第一次打开", level=1)
    add_steps(doc, [
        ("打开安装包", "双击收到的 XDownloaderMac-0.1.0.dmg，等几秒钟，桌面上会出现安装窗口。"),
        ("把 App 拖进“应用程序”", "在安装窗口中，把 XDownloaderMac 图标拖到 Applications（应用程序）文件夹。拖完后可以关闭安装窗口。"),
        ("第一次用右键打开", "到“应用程序”文件夹找到 XDownloaderMac。第一次不要直接双击，请按住 Control 键点一下 App，或者右键点它，再选择“打开”。"),
        ("如果系统仍然拦截", "打开“系统设置 → 隐私与安全性”，往下找到 XDownloaderMac 的提示，点击“仍要打开”，再确认一次。以后通常可以直接双击。"),
        ("允许必要权限", "如果系统询问是否允许访问“下载”文件夹或网络，请选择“允许”。否则文件可能保存不了。"),
    ])
    add_callout(doc, "为什么第一次这么麻烦？", "这是因为当前版本没有经过 Apple 商店公证，并不代表 App 已损坏。请确认安装包来自你信任的人。", LIGHT_YELLOW)

    doc.add_heading("打开后先看连接状态", level=2)
    add_bullets(doc, [
        "右上角显示“后端已连接”：可以正常使用。",
        "显示“检测中”：刚打开时稍等几秒，App 正在启动下载服务。",
        "显示“后端未连接”：点击“重新检测”；还不行就退出 App 后重新打开。",
    ])
    add_callout(doc, "不需要另外安装东西", "这个安装包已经带有下载服务。普通用户不用安装 Python、FFmpeg，也不用打开终端。", LIGHT_BLUE)

    doc.add_heading("2. 下载一个视频", level=1)
    add_steps(doc, [
        ("复制视频链接", "在浏览器里打开视频，复制地址栏中的完整链接。"),
        ("新建任务", "打开 XDownloader，点击右上角“＋”，在“分享链接”输入框里粘贴链接。"),
        ("先点“预览链接”", "App 会读取标题、作者和文件信息。看到预览结果后，再决定保存视频还是提取 MP3。"),
        ("选择保存方式", "选“保存视频”会下载视频；选“提取 MP3”只保存声音。"),
        ("确认添加", "点击“确认添加素材”。任务会出现在左侧素材库，进度、速度和当前步骤会显示在右侧。"),
        ("下载完成后打开文件", "任务显示“已完成”后，可点击“播放”“Finder”或“复制文件”。"),
    ])
    add_callout(doc, "已经下载过怎么办？", "预览时如果显示已有文件，可以直接打开原文件。点“重新下载为新版本”也不会覆盖旧文件。", LIGHT_BLUE, GREEN)

    add_page_break(doc)
    doc.add_heading("任务状态怎么看", level=2)
    add_status_table(doc, [
        ("排队", "任务在等前面的任务", "不用操作，等它自动开始"),
        ("下载中", "正在接收视频或音频", "可查看实时速度和进度"),
        ("合并中", "正在把画面和声音合成", "这时速度可能显示 0，耐心等一会儿"),
        ("已完成", "文件已经保存", "点“播放”或“Finder”"),
        ("已暂停", "任务暂时停下", "点“继续”恢复"),
        ("失败", "网络、登录权限或平台限制导致失败", "先看“诊断建议”，再点对应按钮"),
    ])

    add_page_break(doc)
    doc.add_heading("3. 扫描频道或播放列表", level=1)
    p = doc.add_paragraph("这个功能适合一次查看某个博主的很多视频，再挑需要的视频下载。扫描只读取列表，不会自动下载。")
    p.paragraph_format.space_after = Pt(10)
    add_steps(doc, [
        ("打开扫描窗口", "点击顶部工具栏里的“扫描视频列表”图标。"),
        ("粘贴地址", "可以粘贴 YouTube 频道主页，也可以粘贴播放列表地址。播放列表通常读取更快、更完整。"),
        ("开始扫描", "点击“扫描全部”。如果只想先看一批，可以选择首批扫描。"),
        ("筛选视频", "用“全部 / 会员 / 普通”切换列表。没有会员视频的播放列表，也可以在“全部”或“普通”里看到内容。"),
        ("继续读取更多", "如果页面提示还有内容，点击“继续扫描下一批”，直到显示完整数量。"),
        ("点单条视频下载", "在想要的视频右侧点击“下载”。它会进入原来的任务队列，之后的操作和单个视频下载一样。"),
    ])
    add_callout(doc, "列表里的标记", "“会员”表示需要对应账号权限；“普通”表示公开视频；“已下载”表示本地已经找到同名文件。已下载的视频会变灰，方便一眼区分。", LIGHT_BLUE)
    add_callout(doc, "文件会自动分类", "普通视频默认直接保存在“下载/XDownloader/Videos”。公众号文章会单独分文件夹保存，方便按文章整理。", LIGHT_YELLOW)

    doc.add_heading("4. 管理下载任务", level=1)
    add_bullets(doc, [
        "暂停：暂时停止当前任务，之后可以继续。",
        "继续：从暂停或可恢复的位置接着下载。",
        "取消任务：停止并取消这次下载。",
        "提高 / 降低优先级：决定排队任务先下载哪个。",
        "重试任务：失败后重新执行。先按诊断建议处理，成功率更高。",
        "刷新日志：查看下载器刚才做了什么，失败时最后几行最有用。",
        "清理全部历史：会清理历史记录。使用前仔细看确认提示，避免误删本地文件。",
    ])

    doc.add_heading("速度为什么会突然变成 0", level=2)
    add_bullets(doc, [
        "正在解析链接：还没开始传文件，属于正常情况。",
        "正在合并画面和声音：这一步主要用电脑处理，不走网络。",
        "平台临时限速：等一会儿，App 会尝试恢复或降级策略。",
        "长时间停在同一个百分比：打开日志看最后一条消息，再按诊断建议操作。",
    ])

    doc.add_heading("下载好的文件在哪里", level=2)
    add_callout(doc, "默认位置", "访达 → 下载 → XDownloader\n视频：XDownloader/Videos\n公众号文章：XDownloader/wechat-article-exports\n音频：XDownloader/Audio\n人声分离：XDownloader/Separated", LIGHT_GRAY)

    add_page_break(doc)
    doc.add_heading("5. 设置怎么选", level=1)
    p = doc.add_paragraph("点击顶部齿轮进入设置。普通用户建议保持“自动”，不用逐项调整。")
    p.paragraph_format.space_after = Pt(10)
    add_status_table(doc, [
        ("自动", "默认尽量高速；未插电、低电量或发热时自动降速", "推荐日常使用"),
        ("高速", "使用更多网络和电脑资源", "插电、网络稳定时使用"),
        ("均衡", "速度和耗电比较平衡", "电脑较旧或同时办公时使用"),
        ("省电", "降低并发和资源占用", "使用电池或电脑发热时使用"),
    ])
    doc.add_heading("其他设置", level=2)
    add_bullets(doc, [
        "同时下载任务：数字越大不一定越快，还可能触发平台限速。一般保持默认。",
        "直连分片下载：适合服务器支持分片的文件，建议保持开启。",
        "速度限制：留空表示不限速。需要边下载边开会时可以限制。",
        "夜间下载：打开后，任务只在设置的时间段内运行。",
        "应用并重启后端：修改性能设置后点击它，新设置才会生效。",
    ])

    add_page_break(doc)
    doc.add_heading("6. 常见问题", level=1)
    doc.add_heading("App 提示“无法打开”或“无法验证开发者”", level=2)
    add_bullets(doc, [
        "确认 DMG 是从可信的人那里拿到的。",
        "在“应用程序”里右键 XDownloaderMac，选择“打开”。",
        "还不行：系统设置 → 隐私与安全性 → 仍要打开。",
    ])

    doc.add_heading("显示“后端未连接”", level=2)
    add_bullets(doc, [
        "点击右上角“重新检测”，等待 5 至 10 秒。",
        "完全退出 XDownloader，再重新打开。",
        "不要同时运行多个旧版本 XDownloader。",
        "如果一直失败，把任务日志和错误截图发给维护人员。",
    ])

    doc.add_heading("网页能播放，但 App 下载失败", level=2)
    add_bullets(doc, [
        "网页可能用了你的 YouTube 登录状态，下载器暂时没有拿到同样的权限。",
        "先在 Chrome 里确认这个账号确实可以播放完整视频。",
        "在失败任务的“诊断建议”中选择上传 cookies.txt，再重试。",
        "会员、年龄限制、地区限制或平台验证视频，更容易需要登录凭证。",
    ])
    add_callout(doc, "保护账号", "cookies.txt 相当于临时登录凭证。不要发给陌生人，不要上传到网盘或聊天群。用完后如果担心泄露，可以退出 YouTube 账号或修改密码。", LIGHT_RED, RGBColor(155, 28, 28))

    doc.add_heading("扫描列表很慢或超时", level=2)
    add_bullets(doc, [
        "优先使用播放列表地址，通常比频道主页更稳定。",
        "大型列表会分批读取；先等首批显示，再继续扫描下一批。",
        "确认 Chrome 中 YouTube 可以正常打开，代理没有断开。",
        "超时后可以直接再点一次扫描，不会自动下载任何视频。",
    ])

    doc.add_heading("磁盘空间不足", level=2)
    add_bullets(doc, [
        "到“系统设置 → 通用 → 存储空间”检查剩余空间。",
        "高清视频在下载和合并时可能临时占用接近成品两倍的空间。",
        "清出空间后回到失败任务，点击“重试任务”。",
    ])

    doc.add_heading("7. 使用提醒", level=1)
    add_bullets(doc, [
        "只下载你有权保存和使用的内容。",
        "会员视频需要你自己的有效会员权限，App 不会绕过平台权限。",
        "不要把 cookies.txt、账号密码或私人下载文件发给别人。",
        "下载速度受网站、网络、代理、电脑性能和磁盘速度共同影响。",
        "遇到失败时，先保留任务和日志，方便定位原因。",
    ])
    add_callout(doc, "需要别人帮你排查时", "请提供：macOS 版本、App 中的错误提示、任务日志最后 10 行、视频链接，以及是否能在浏览器正常播放。不要提供账号密码。", LIGHT_BLUE)

    set_header_footer(doc)
    doc.core_properties.title = "XDownloader 用户使用手册"
    doc.core_properties.subject = "macOS 版安装、下载和故障处理说明"
    doc.core_properties.author = "XDownloader"
    doc.save(OUTPUT)
    print(OUTPUT)


if __name__ == "__main__":
    build_manual()
