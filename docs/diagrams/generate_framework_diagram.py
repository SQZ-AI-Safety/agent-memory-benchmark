"""Generate the single, fixed-layout AMB/DSH report diagram (standard library only)."""
from html import escape
from pathlib import Path

OUT = Path(__file__).with_name('amb-dsh-framework.svg')
parts = ['''<svg xmlns="http://www.w3.org/2000/svg" width="1920" height="1080" viewBox="0 0 1920 1080" role="img" aria-labelledby="title desc">
<title id="title">AMB 与 DeepSeek Harness：启动、MCP 查询与结果返回</title>
<desc id="desc">AMB、SDK 调用脚本和 DSH Runtime 三个进程的启动、MCP 记忆查询与结果返回关系。</desc>
<defs>
  <marker id="blue" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto-start-reverse"><path d="M1 1 L8 5 L1 9 Z" fill="#356AA0"/></marker>
  <marker id="green" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto-start-reverse"><path d="M1 1 L8 5 L1 9 Z" fill="#158271"/></marker>
  <marker id="gray" markerWidth="10" markerHeight="10" refX="8" refY="5" orient="auto-start-reverse"><path d="M1 1 L8 5 L1 9 Z" fill="#63758A"/></marker>
</defs>
<style>
text { font-family: 'Noto Sans CJK SC', 'Microsoft YaHei', sans-serif; fill: #19344F; }
.title { font-size: 39px; font-weight: 700; }
.group { font-size: 27px; font-weight: 700; }
.body { font-size: 24px; }
.small { font-size: 21px; fill: #52697E; }
.tiny { font-size: 19px; fill: #52697E; }
.node { font-size: 25px; font-weight: 700; }
.step { font-size: 22px; font-weight: 700; fill: white; }
.edge { font-size: 21px; font-weight: 500; }
</style>
<rect width="1920" height="1080" fill="#FFFFFF"/>
''']


def text(x, y, value, cls='body', anchor='start', fill=None):
    extra = f' style="fill:{fill}"' if fill else ''
    parts.append(f'<text x="{x}" y="{y}" class="{cls}" text-anchor="{anchor}"{extra}>{escape(value)}</text>')


def rect(x, y, w, h, fill='#FFFFFF', stroke='#B7C9DA', radius=16):
    parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="1.6"/>')


def path(d, color='blue', dashed=False, both=False):
    colors = {'blue': '#356AA0', 'green': '#158271', 'gray': '#63758A'}
    dash = ' stroke-dasharray="9 7"' if dashed else ''
    start = f' marker-start="url(#{color})"' if both else ''
    parts.append(f'<path d="{d}" fill="none" stroke="{colors[color]}" stroke-width="2.8" stroke-linejoin="round" marker-end="url(#{color})"{start}{dash}/>')


def badge(x, y, n, color='#356AA0'):
    parts.append(f'<circle cx="{x}" cy="{y}" r="19" fill="{color}"/>')
    text(x, y + 8, str(n), 'step', 'middle')


def label(x, y, value, width, color='#19344F'):
    rect(x - width / 2, y - 25, width, 35, '#FFFFFF', '#FFFFFF', 6)
    text(x, y, value, 'edge', 'middle', color)


text(60, 65, 'AMB × DeepSeek Harness', 'title')
parts.append('<g transform="translate(0 -40)">')

# Aligned process frames; blank middle space is reserved for MCP communication.
rect(60, 300, 540, 790, '#F5F9FF', '#ABC3DC', 22)
rect(680, 300, 500, 790, '#FAF8FD', '#C5B8DC', 22)
rect(1260, 300, 600, 790, '#F3FAF7', '#ABCDBF', 22)
text(90, 342, '进程 ①｜AMB', 'group')
text(710, 342, '进程 ②｜SDK 调用脚本', 'group')
text(1290, 342, '进程 ③｜DSH Runtime', 'group')

# Entry and model service are deliberately outside the process frames.
rect(100, 150, 460, 110, '#173B60', '#173B60')
badge(133, 183, 1, '#4D7FAF')
text(330, 191, '启动实验', 'node', 'middle', '#FFFFFF')
text(330, 233, 'scripts/run_dsh.sh', 'body', 'middle', '#FFFFFF')
rect(1300, 150, 440, 110, '#FFF7E8', '#D7B77F')
text(1520, 190, '远端模型 API', 'node', 'middle')
text(1520, 233, '模型推理 · 生成回答或工具调用请求', 'small', 'middle')

# Process 1: data stays with AMB; Mode invokes the external runtime.
rect(100, 380, 460, 110, '#FFFFFF', '#91AED0')
badge(133, 413, 2)
text(330, 419, 'Runner', 'node', 'middle')
text(330, 461, '调用 Dataset，读取历史材料与问题', 'small', 'middle')
rect(100, 550, 210, 130, '#FFFFFF', '#91AED0')
badge(129, 581, 3)
text(205, 624, 'MemoryProvider', 'small', 'middle', '#173B60')
text(205, 657, '保存历史材料', 'small', 'middle')
rect(350, 550, 210, 130, '#FFFFFF', '#91AED0')
badge(379, 581, 4)
text(455, 624, 'DSHMode', 'node', 'middle')
text(455, 657, '执行一道题', 'small', 'middle')
rect(350, 790, 210, 110, '#E9F5F1', '#85B9AA')
text(455, 833, 'MCP Server', 'node', 'middle')
text(455, 872, '提供 recall 工具', 'small', 'middle')

# Process 2: distinguish script location from interpreter/runtime location.
text(720, 405, '脚本位于 AMB 仓库', 'body')
text(720, 445, '使用 deepseek-harness/.venv 的 Python', 'tiny')
rect(720, 550, 400, 95, '#FFFFFF', '#B8A5D2')
badge(752, 582, 5, '#79639B')
text(920, 591, 'run_dsh_sdk.py', 'node', 'middle')
text(920, 625, '读取题目、模型配置、MCP 地址', 'small', 'middle')
rect(720, 690, 400, 70, '#F0EAF8', '#B8A5D2')
text(920, 734, 'DeepSeek Harness SDK', 'node', 'middle')

# Process 3: the actual model/tool loop and its MCP client.
text(1300, 405, 'Agent 在本进程执行', 'body')
text(1300, 445, '由 SDK 启动已安装的 runtime', 'small')
rect(1300, 550, 440, 130, '#FFFFFF', '#85B9AA')
badge(1333, 582, 6, '#158271')
text(1520, 603, 'Agent 执行循环', 'node', 'middle')
text(1520, 647, '模型决定：调用工具，或给出最终回答', 'small', 'middle')
rect(1300, 790, 440, 110, '#E9F5F1', '#85B9AA')
text(1520, 833, 'MCP Client', 'node', 'middle')
text(1520, 872, '将 recall 请求发送给 AMB', 'small', 'middle')

# Return lane is kept at the bottom, away from startup and tool traffic.
rect(100, 980, 460, 80, '#EAF0F7', '#A7B9CD')
text(330, 1014, 'DSHMode 接收结果 → Runner', 'node', 'middle')
text(330, 1045, '保存回答与执行记录', 'small', 'middle')
rect(720, 980, 400, 80, '#F0EAF8', '#B8A5D2')
text(920, 1014, 'SDK 收集结果', 'node', 'middle')
text(920, 1045, '脚本经 stdout 输出 JSON', 'small', 'middle')

# Startup/control arrows.
path('M 480 260 V 380')
label(526, 292, '启动 AMB', 120)
path('M 205 490 V 550')
label(205, 531, 'ingest', 90)
path('M 455 490 V 550')
label(455, 531, '逐题执行', 105)
path('M 560 598 H 720')
label(640, 565, '启动脚本', 115)
text(640, 634, 'stdin JSON', 'tiny', 'middle')
path('M 920 645 V 690')
path('M 1120 725 H 1215 V 615 H 1300')
label(1215, 705, '启动 DSH', 118)
text(1215, 747, '提交题目', 'tiny', 'middle')
path('M 455 680 V 790')
label(455, 745, '启动 MCP Server', 190)

# Model requests run vertically on the right, with no cross-process zigzags.
path('M 1690 550 V 260', 'blue', both=True)
label(1690, 494, '模型请求 / 响应', 188)

# Tool calls and tool results have their own two straight horizontal lanes.
path('M 1520 680 V 790', 'green', both=True)
label(1520, 745, '调用工具 / 返回结果', 235, '#116D5F')
path('M 1300 824 H 560', 'green')
label(930, 813, '⑦ MCP / HTTP：recall(query, k)', 390, '#116D5F')
path('M 560 874 H 1300', 'green')
label(930, 916, '⑧ 记忆文本 → 作为工具结果进入模型上下文', 490, '#116D5F')
path('M 350 845 H 205 V 680', 'green', both=True)
label(205, 735, 'retrieve()', 130, '#116D5F')
text(205, 771, '查询当前 memory', 'tiny', 'middle')

# Runtime → SDK → Mode/Runner, kept distinct from memory queries.
path('M 1740 640 H 1805 V 1020 H 1120', 'gray', dashed=True)
label(1465, 1005, '⑨ 最终回答＋执行记录', 290, '#52697E')
path('M 720 1020 H 560', 'gray', dashed=True)
label(640, 1005, '返回 JSON', 115, '#52697E')

parts.append('</g></svg>')
OUT.write_text('\n'.join(parts), encoding='utf-8')
print(OUT)
