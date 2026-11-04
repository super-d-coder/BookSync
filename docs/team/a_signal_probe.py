"""判对信号离线探针；只读真值，不把真实错架当成 OCR 错误。"""
import json
import re
from pathlib import Path
ROOT = Path(__file__).resolve().parents[2]

def key(value):
    # 分类号按字符层级比较，种次号数字段按自然数比较；不调用引擎。
    cls, _, cutter = value.partition('/')
    parts = tuple((0, int(x)) if x.isdigit() else (1, x) for x in re.findall(r'\d+|[^\d]+', cutter))
    return cls, parts

def main():
    truth=json.loads((ROOT/'data/truth/34B-5-2.json').read_text('utf-8'))
    books=[b for b in truth['books'] if b.get('call_no')]
    flags=[]
    for prev,cur in zip(books,books[1:]):
        a=re.sub(r'\s*\(.*','',prev['call_no']); b=re.sub(r'\s*\(.*','',cur['call_no'])
        if key(a)>key(b): flags.append([prev['seq'],cur['seq']])
    print(json.dumps({'source':'data/truth/34B-5-2.json','readable_entries':len(books),
       'descending_pairs':flags,'flagged_books':len({n for pair in flags for n in pair}),
       'precision':None,'recall':None,
       'conclusion':'不上界面：真值中的逆序也会命中，不能证明 OCR 错误；没有当前识别输出与逐本错误标注，不能算 precision/recall。'},ensure_ascii=False,indent=2))
if __name__=='__main__': main()
