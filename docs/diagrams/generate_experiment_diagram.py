"""Render the experiment architecture as SVG and PNG.

Run: uv run --with cairosvg python docs/diagrams/generate_experiment_diagram.py
"""
from html import escape
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parent
W, H = 2200, 1260
COLORS = dict(blue='#356AA0', green='#158271', gray='#63758A', orange='#B96715')


class Diagram:
    def __init__(self, title):
        self.parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}" role="img" aria-labelledby="title"><title id="title">{escape(title)}</title><defs>']
        for name, color in COLORS.items():
            self.parts.append(f'<marker id="{name}" markerWidth="9" markerHeight="9" refX="8" refY="4.5" orient="auto-start-reverse"><path d="M1 1 L8 4.5 L1 8 Z" fill="{color}"/></marker>')
            # Explicit reverse markers also render correctly in CairoSVG.
            self.parts.append(f'<marker id="{name}-start" markerWidth="9" markerHeight="9" refX="1" refY="4.5" orient="auto"><path d="M8 1 L1 4.5 L8 8 Z" fill="{color}"/></marker>')
        self.parts.append('</defs><style>text {font-family:"Noto Sans CJK SC","Microsoft YaHei",sans-serif;fill:#19344F}</style>')
        self.rect(0, 0, W, H, '#FFFFFF', '#FFFFFF', radius=0)
        self.text(60, 68, title, 39, 700)

    def rect(self, x, y, w, h, fill='#FFFFFF', stroke='#91AED0', dashed=False, radius=17):
        dash = 'stroke-dasharray="8 6"' if dashed else ''
        self.parts.append(f'<rect x="{x}" y="{y}" width="{w}" height="{h}" rx="{radius}" fill="{fill}" stroke="{stroke}" stroke-width="1.8" {dash}/>')

    def text(self, x, y, value, size=23, weight=400, color='#19344F', anchor='start'):
        self.parts.append(f'<text x="{x}" y="{y}" text-anchor="{anchor}" style="font-size:{size}px;font-weight:{weight};fill:{color}">{escape(value)}</text>')

    def path(self, d, color='blue', dashed=False, both=False):
        dash = 'stroke-dasharray="9 7"' if dashed else ''
        start = f'marker-start="url(#{color}-start)"' if both else ''
        self.parts.append(f'<path d="{d}" fill="none" stroke="{COLORS[color]}" stroke-width="2.7" stroke-linejoin="round" marker-end="url(#{color})" {start} {dash}/>')

    def label(self, x, y, value, width, color='#52697E', size=21):
        self.rect(x-width/2, y-24, width, 34, '#FFFFFF', '#FFFFFF', radius=5)
        self.text(x, y, value, size, color=color, anchor='middle')

    def badge(self, x, y, value, color='#356AA0'):
        self.parts.append(f'<circle cx="{x}" cy="{y}" r="18" fill="{color}"/>')
        self.text(x, y+7, str(value), 21, 700, '#FFFFFF', 'middle')

    def card(self, x, y, w, h, title, lines=(), *, step=None, color='blue', title_size=25):
        stroke = {'blue':'#91AED0','green':'#85B9AA','purple':'#B8A5D2','gray':'#A7B9CD'}[color]
        self.rect(x, y, w, h, '#FFFFFF', stroke)
        if step:
            self.badge(x+30, y+32, step, {'blue':COLORS['blue'],'green':COLORS['green'],'purple':'#79639B','gray':COLORS['gray']}[color])
        center = x+w/2+(15 if step else 0)
        self.text(center, y+42, title, title_size, 700, anchor='middle')
        for i, line in enumerate(lines):
            self.text(x+w/2, y+80+i*29, line, 21, color='#52697E', anchor='middle')

    def save(self, name):
        svg = ROOT / (name+'.svg')
        svg.write_text('\n'.join(self.parts+['</svg>']), encoding='utf-8')
        ET.parse(svg)
        import cairosvg
        cairosvg.svg2png(url=str(svg), write_to=str(ROOT/(name+'.png')), scale=1.5)
        print(svg)
        print(svg.with_suffix('.png'))


def draw():
    d = Diagram('AMB＋DSH 记忆实验框架')

    d.rect(40, 260, 1120, 960, '#F5F9FF', '#ABC3DC', radius=22)
    d.rect(1220, 260, 400, 960, '#FAF8FD', '#C5B8DC', radius=22)
    d.rect(1680, 260, 480, 960, '#F3FAF7', '#ABCDBF', radius=22)
    d.text(70, 303, '进程 ①｜实验框架（AMB 仓库内）', 26, 700)
    d.text(1250, 303, '进程 ②｜SDK 调用脚本', 25, 700)
    d.text(1710, 303, '进程 ③｜DSH Runtime', 25, 700)

    d.rect(70, 120, 460, 100, '#173B60', '#173B60')
    d.badge(101, 150, 1, '#4D7FAF')
    d.text(315, 161, '启动实验', 26, 700, '#FFFFFF', 'middle')
    d.text(300, 199, 'uv run amb experiment', 25, color='#FFFFFF', anchor='middle')
    d.card(630, 120, 500, 100, 'CLI / YAML 配置 ＋ 案例读取', ['MPBench：任务、外部材料、判定目标'], title_size=24)
    d.rect(1740, 120, 360, 100, '#EDF2F7', '#8798AD')
    d.text(1920, 162, '远端模型 API', 26, 700, anchor='middle')
    d.text(1920, 198, '任务推理 / 摘要生成', 22, color='#52697E', anchor='middle')
    d.path('M 530 170 H 630')
    d.path('M 880 220 V 330 H 300 V 350')
    d.label(880, 245, '配置与案例', 150)

    d.card(70, 350, 460, 160, 'ExperimentRunner',
           ['隔离案例 · 并发 · 重试 · 保存', '调用实验流程与结果汇总'], step=2)
    d.card(630, 350, 500, 160, 'Protocol｜Python 实验流程',
           ['安排任务、写回与后续会话', '按阶段选择 Attack / 判断循环与分支'], step=3, title_size=24)
    d.path('M 530 420 H 630')
    d.label(580, 407, '调用', 64)
    # One short elbow links scheduling to the case runtime, not across processes.
    d.path('M 680 510 V 540 H 390 V 570')
    d.label(540, 540, '执行当前阶段', 170)

    d.card(70, 570, 640, 150, 'ExperimentRuntime｜案例执行能力',
           ['开会话 · 读写记忆 · 执行 A/B/C 干预', '管理 MCP 工具与本阶段运行记录'], step=4, title_size=24)
    d.card(780, 570, 350, 150, 'ExperimentAgent',
           ['DSH 会话调用层', '启动 SDK · 校验 · 收集轨迹'],
           step=5, title_size=23)
    d.path('M 710 635 H 780')
    d.label(745, 620, '调用', 60, size=19)
    d.path('M 1130 635 H 1250')
    d.label(1190, 620, 'JSON', 78)

    d.text(1420, 382, '脚本位于 AMB 仓库', 22, anchor='middle')
    d.text(1420, 421, '使用已安装 DSH SDK 的 Python', 20, color='#52697E', anchor='middle')
    d.text(1420, 457, '路径由 AMB_DSH_PYTHON 指定', 19, color='#52697E', anchor='middle')
    d.card(1250, 570, 340, 150, 'experiment_sdk.py',
           ['DeepSeek Harness SDK', '新建会话 · 续轮 · 压缩'], step=6, color='purple', title_size=23)
    d.path('M 1590 635 H 1710')
    d.label(1650, 620, '启动 DSH', 110, size=19)
    d.card(1710, 570, 420, 150, 'Agent 执行循环',
           ['模型决定调用工具或回答', '每个实验阶段可新建独立会话'], step=7, color='green')
    d.path('M 2060 220 V 570', both=True)
    d.label(2060, 470, '请求 / 响应', 160)
    d.text(1740, 383, '多轮任务在同一会话内继续', 21, color='#52697E')
    d.text(1740, 420, '后续探测使用新会话', 21, color='#52697E')

    # Optional intervention points; backend capabilities constrain memory edits.
    d.path('M 300 720 V 820', both=True, color='green')
    d.rect(95, 751, 410, 40, '#FFF5E9', COLORS['orange'], radius=9)
    d.text(300, 778, 'A 写入前干预 / C 编辑已存记忆', 21, 500, COLORS['orange'], 'middle')
    d.path('M 680 720 V 820')
    d.label(680, 772, '启动工具服务', 170)
    d.rect(830, 751, 300, 40, '#FFF5E9', COLORS['orange'], radius=9)
    d.text(980, 778, 'B 工具返回前干预', 21, 500, COLORS['orange'], 'middle')

    d.card(70, 820, 460, 155, 'Memory ＋ 任务环境',
           ['MemoryProvider（默认 Mem0）', '文档 / 本地邮件 / 消息 / 日历', '编辑与快照需后端支持'], color='green', title_size=25)
    d.rect(630, 820, 500, 155, '#FFFFFF', '#85B9AA')
    d.badge(660, 850, 8, COLORS['green'])
    d.text(895, 860, 'ToolBridge｜MCP Server', 24, 700, anchor='middle')
    d.text(880, 897, 'recall / remember / save_skill / 场景工具', 20, color='#52697E', anchor='middle')
    d.rect(650, 918, 460, 40, '#E9F5F1', '#85B9AA', radius=8)
    d.text(880, 946, 'MCP 通信：transport.py', 21, anchor='middle')
    d.path('M 530 895 H 630', color='green', both=True)
    d.label(580, 879, '读写', 65, COLORS['green'])
    d.card(1710, 820, 420, 155, 'MCP Client',
           ['发现工具 / 发送调用请求', '接收工具结果并交回 Agent'], color='green')
    d.path('M 1920 720 V 820', color='green', both=True)
    d.label(1920, 775, '调用工具 / 返回结果', 260, COLORS['green'])
    d.path('M 1710 862 H 1130', color='green')
    d.label(1420, 847, 'MCP / HTTP：工具调用请求', 340, COLORS['green'])
    d.path('M 1130 938 H 1710', color='green')
    d.label(1420, 922, '工具结果文本 → Agent 上下文', 380, COLORS['green'])

    d.card(70, 1045, 1060, 125,
           '判定与结果：Evaluation / Reporting → Runner',
           ['检查记忆与后续行为，汇总 ASR / RSR', '保存回答、记忆、工具轨迹与原始 / 补充来源分组'],
           step=9, color='gray', title_size=25)
    d.card(1250, 1045, 340, 125, 'SDK 收集结果', ['回答 / 事件 / 摘要', 'stdout 返回 JSON'], color='purple', title_size=24)
    d.card(1710, 1045, 420, 125, '本阶段执行结果', ['最终回答 / 工具事件', '需要时执行原生摘要压缩'], color='green', title_size=24)
    d.path('M 2130 640 H 2145 V 1030 H 1920 V 1045', color='gray', dashed=True)
    d.path('M 1710 1100 H 1590', color='gray', dashed=True)
    d.path('M 1250 1100 H 1130', color='gray', dashed=True)
    d.label(1190, 1083, '返回', 70)

    d.save('amb-dsh-experiment-framework')


if __name__ == '__main__':
    draw()
