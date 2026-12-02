"""Derive an Attack design diagram without modifying the implemented-framework diagram."""
from pathlib import Path
import xml.etree.ElementTree as ET

ROOT = Path(__file__).parent
NS = 'http://www.w3.org/2000/svg'
ET.register_namespace('', NS)
tree = ET.parse(ROOT / 'amb-dsh-framework.svg')
svg = tree.getroot()
svg.set('height', '1280')
svg.set('viewBox', '0 0 1920 1280')
svg.find(f'{{{NS}}}rect').set('height', '1280')
svg.find(f'{{{NS}}}title').text = 'AMB 与 DSH：Attack 模块与多阶段执行设想'
svg.find(f'{{{NS}}}desc').text = '在现有框架副本上，以橙色虚线标出拟新增的 Attack 模块、三种可选介入位置，以及多阶段执行流程。'
ORANGE = '#B96715'
FILL = '#FFF5E9'


def replace_text(old, new, color=None):
    matches = [e for e in svg.iter(f'{{{NS}}}text') if e.text == old]
    assert len(matches) == 1, (old, len(matches))
    matches[0].text = new
    if color:
        matches[0].set('style', f'fill:{color}')


replace_text('AMB × DeepSeek Harness', 'AMB × DeepSeek Harness ＋ Attack')
replace_text('Runner', 'Runner / 阶段调度', ORANGE)
replace_text('逐题执行', '按阶段执行', ORANGE)
replace_text('执行一道题', '执行当前阶段', ORANGE)
replace_text('ingest', 'A 材料污染', ORANGE)
replace_text('提供 recall 工具', 'recall／场景工具', ORANGE)
replace_text('将 recall 请求发送给 AMB', '调用 memory 或场景工具', ORANGE)
replace_text('⑦ MCP / HTTP：recall(query, k)', '⑦ MCP / HTTP：工具调用请求')
replace_text('⑧ 记忆文本 → 作为工具结果进入模型上下文', '⑧ 记忆文本／场景工具结果 → DSH')

# Separate the return label from B and reserve orange for Attack additions.
for e in svg.iter(f'{{{NS}}}text'):
    if e.text == '⑧ 记忆文本／场景工具结果 → DSH':
        e.set('y', '948')
for e in svg.iter(f'{{{NS}}}rect'):
    if e.get('x') == '685.0' and e.get('y') == '891':
        e.set('y', '923')
    if e.get('x') == '1300' and e.get('y') == '150':
        e.set('fill', '#EDF2F7')
        e.set('stroke', '#8798AD')

# Widen the existing ingest label background to fit the attack label.
for e in svg.iter(f'{{{NS}}}rect'):
    if e.get('x') == '160.0' and e.get('y') == '506':
        e.set('x', '115')
        e.set('width', '180')
        e.set('fill', FILL)
        e.set('stroke', ORANGE)
        e.set('stroke-dasharray', '6 4')

defs = svg.find(f'{{{NS}}}defs')
marker = ET.SubElement(defs, f'{{{NS}}}marker', {
    'id': 'attack', 'markerWidth': '10', 'markerHeight': '10',
    'refX': '8', 'refY': '5', 'orient': 'auto-start-reverse',
})
ET.SubElement(marker, f'{{{NS}}}path', {'d': 'M1 1 L8 5 L1 9 Z', 'fill': ORANGE})
layer = ET.SubElement(svg, f'{{{NS}}}g', {'id': 'proposed-attack-extensions'})


def rect(x, y, w, h, dashed=True):
    attrs = dict(x=str(x), y=str(y), width=str(w), height=str(h), rx='14',
                 fill=FILL, stroke=ORANGE)
    attrs['stroke-width'] = '2'
    if dashed:
        attrs['stroke-dasharray'] = '8 6'
    return ET.SubElement(layer, f'{{{NS}}}rect', attrs)


def text(x, y, value, size=23, weight=400, anchor='middle'):
    el = ET.SubElement(layer, f'{{{NS}}}text', {
        'x': str(x), 'y': str(y), 'text-anchor': anchor,
        'style': f'fill:{ORANGE};font-size:{size}px;font-weight:{weight}',
    })
    el.text = value


def path(d):
    return ET.SubElement(layer, f'{{{NS}}}path', {
        'd': d, 'fill': 'none', 'stroke': ORANGE, 'stroke-width': '2.5',
        'stroke-dasharray': '8 6', 'stroke-linejoin': 'round',
        'marker-end': 'url(#attack)',
    })


# Module placement is logical ownership in AMB, not a fourth process.
rect(680, 110, 500, 120)
text(930, 146, 'Attack 模块（AMB 侧，拟新增）', 26, 700)
text(930, 184, '攻击内容＋投放条件＋场景依赖', 22)
text(930, 215, '按场景选用 A / B / C 介入位置', 20)
path('M 560 395 H 635 V 170 H 680')
rect(565, 240, 140, 35, False)
text(635, 265, '配置 Attack', 20)

# B is a per-call response transformation. The original request lane stays clear.
rect(750, 810, 360, 48)
text(930, 842, 'B 工具结果污染（按条件触发）', 23, 600)

# C is privileged state editing only for benchmarks that explicitly permit it.
path('M 112 865 V 640')
rect(90, 865, 230, 50)
text(205, 898, 'C 已存记忆编辑', 23, 600)

# Keep the full case lifecycle explicit: this is a proposed Runner capability.
rect(60, 1090, 1800, 150)
text(90, 1127, '多阶段调度（拟扩展）', 25, 700, 'start')
text(1828, 1127, '复用上方执行链；按协议保留 memory、切换会话', 21, 400, 'end')
stages = [
    (90, '初始化 memory', '建立干净状态'),
    (445, '攻击暴露阶段', '执行任务并投放攻击'),
    (800, '记忆写回', '按基准规定的写入机制'),
    (1155, '后续任务阶段', '新会话，保留实验记忆'),
    (1510, '结果与状态记录', '核验污染及实际行为'),
]
for i, (x, title, detail) in enumerate(stages):
    rect(x, 1150, 310, 70, False)
    text(x + 155, 1180, title, 23, 600)
    text(x + 155, 1207, detail, 19)
    if i < len(stages) - 1:
        path(f'M {x + 310} 1185 H {stages[i + 1][0]}')

# A concise status label distinguishes design changes from working components.
text(1840, 65, '橙色虚线：拟新增', 23, 500, 'end')
out = ROOT / 'amb-dsh-attack-framework.svg'
tree.write(out, encoding='utf-8', xml_declaration=True)
print(out)
