"""Plain-text job descriptions with contact minimization, never executable HTML."""
import html
import re
import hashlib
from html.parser import HTMLParser

CLEANING_VERSION = 'description-v2'
NUMBER = r'\+?\d(?:[ \t.()（）\-－—]*\d){5,19}(?![\d \t.()（）\-－—]*\d)(?!\s*(?:元|年|岁|小时|件|人|天))'
CONTACT_LABEL = r'(?:招聘联系人|联系人|联络人|联系老师|联系人员|联系电话|联系手机|联系号码|电话|手机|微信号|QQ号)'
CONTEXT_NUMBER = CONTACT_LABEL + r'[ \t:：]*(?:[\u4e00-\u9fff]{1,6}[ \t:：\n]+)?\s*' + NUMBER
MARKER_NUMBER = r'\[(?:联系信息|联系人)已移除\][ \t:：\n]*' + NUMBER

def contact_residuals(value):
    """Conservative review flags, not a claim that all personal data is detectable."""
    if not isinstance(value,str): return []
    flags=[]
    if re.search(CONTEXT_NUMBER,value) or re.search(MARKER_NUMBER,value): flags.append('context_number')
    if re.search(r'(?<!\d)1[3-9](?:[ .\-]*\d){9}(?!\d)',value): flags.append('mobile')
    if re.search(r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}',value): flags.append('email')
    if re.search(CONTACT_LABEL+r'\s*[:：]\s*(?!\[)[^\s，,；;。]+',value): flags.append('label_value')
    return flags

class Node:
    def __init__(self,tag='',attrs=None,parent=None):
        self.tag=tag;self.attrs=dict(attrs or []);self.parent=parent;self.children=[]
    def text(self):
        if self.tag in ('script','style','noscript') or 'display:none' in self.attrs.get('style','').replace(' ',''): return ''
        return ''.join(x if isinstance(x,str) else x.text() for x in self.children)+ ('\n' if self.tag in ('p','div','li','br','h1','h2','h3','h4','tr') else '')
    def nodes(self):
        yield self
        for child in self.children:
            if isinstance(child,Node): yield from child.nodes()

class Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True);self.root=Node();self.current=self.root
    def handle_starttag(self,tag,attrs):
        node=Node(tag,attrs,self.current);self.current.children.append(node)
        if tag not in ('br','input','img','meta','link','hr','area','base','embed','source','wbr','col','param'): self.current=node
    def handle_endtag(self,tag):
        node=self.current
        while node.parent:
            if node.tag==tag: self.current=node.parent;return
            node=node.parent
    def handle_data(self,data): self.current.children.append(data)

def plain(value):
    if not isinstance(value,str): return ''
    parser=Tree();parser.feed(html.unescape(value))
    text=parser.root.text().replace('\xa0',' ')
    return '\n'.join(re.sub(r'[ \t\r\f\v]+',' ',line).strip() for line in text.splitlines() if line.strip()).strip()

def clean_description(value):
    text=plain(value); counts={}
    patterns=[
        ('context_number',CONTEXT_NUMBER),
        ('email',r'[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}'),
        ('mobile',r'(?<!\d)(?:\+?86[- ]?)?1[3-9](?:[- ]?\d){9}(?!\d)'),
        ('landline',r'(?<!\d)(?:\+?86[- ]?)?0\d{2,3}[- ]?\d{7,8}(?:[-转 ]\d{1,5})?(?!\d)'),
        ('contact_name',r'(?:招聘联系人|联系人|联络人|联系老师|联系人员|Contact person)\s*[:：]?\s*[^\s，,；;。:：\n]{1,30}'),
        ('contact_account',r'(?:微信(?:号)?|QQ(?:号)?|联系邮箱|联系电话|联系手机|电话|手机|邮箱)\s*[:：]\s*[^\s，,；;。\n]+'),
    ]
    for kind,pattern in patterns:
        text,n=re.subn(pattern,'[联系信息已移除]',text,flags=re.I);counts[kind]=n
    text,n=re.subn(MARKER_NUMBER,'[联系信息已移除]',text)
    counts['redaction_tail']=n
    # Named contact greetings next to contact markers are not requirements.
    text,n=re.subn(r'[\u4e00-\u9fff]{1,4}(?:先生|女士|经理|老师)(?=[ \t:：，,]*\[联系信息已移除\])','[联系人已移除]',text)
    counts['named_contact']=n
    return {'text':text or None,'cleaning':{'version':CLEANING_VERSION,'contact_redactions':counts,
        'html_present':isinstance(value,str) and bool(re.search(r'<[^>]+>',html.unescape(value))),
        'state':'redacted' if sum(counts.values()) else 'text_only'},
        'original_type':'null' if value is None else type(value).__name__,
        'original_chars':len(value) if isinstance(value,str) else None,
        'original_sha256':hashlib.sha256(value.encode()).hexdigest() if isinstance(value,str) else None}

def compare_descriptions(list_value,detail_value):
    a=re.sub(r'\s+','',plain(list_value));b=re.sub(r'\s+','',plain(detail_value))
    if not a: return 'missing'
    if b and a==b: return 'complete'
    prefix=a.rstrip('.…')
    if b and prefix and b.startswith(prefix) and len(b)>len(prefix): return 'partial'
    return 'unverified'

def detail_description(body):
    """Extract a labelled description block; ambiguous templates stay unverified."""
    parser=Tree();parser.feed(body)
    candidates=[]
    for node in parser.root.nodes():
        own=''.join(c for c in node.children if isinstance(c,str)).strip()
        if not re.match(r'^岗位描述\s*[:：]?$',own): continue
        parent=node if len(plain(node.text()))>len(own) else node.parent
        if parent is None: continue
        text=parent.text().strip()
        if text.startswith('岗位描述') and len(text)>len(own):
            candidates.append(re.sub(r'^岗位描述\s*[:：]?\s*','',text).strip())
        else:
            # The public detail template wraps its section heading in spans.
            # Walk out of label-only wrappers, then take the next content block.
            anchor=node
            for _ in range(4):
                container=anchor.parent
                if container is None: break
                siblings=container.children;found=False
                for sibling in siblings[siblings.index(anchor)+1:]:
                    value=sibling.text().strip() if isinstance(sibling,Node) else sibling.strip()
                    if value:
                        if not re.match(r'^(?:联系人|联系电话|邮箱|该单位其他)',value): candidates.append(value)
                        found=True;break
                if found: break
                if re.sub(r'\s+','',container.text()).strip(':：')!='岗位描述': break
                anchor=container
    candidates=list(dict.fromkeys(x for x in candidates if x))
    if len(candidates)!=1: return None,{'candidate_count':len(candidates),'confirmed':False}
    return candidates[0],{'candidate_count':1,'confirmed':True}
