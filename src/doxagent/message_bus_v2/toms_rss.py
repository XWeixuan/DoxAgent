"""SAX selection for Tom's full-content RSS; discard duplicate article HTML."""
from lxml import etree
from xml.sax.saxutils import escape


class FeedFields:
    fields={'title','link','guid','pubDate','published','updated','summary','description'}
    def __init__(self):
        self.depth=0;self.item_depth=None;self.field=None;self.parts=[];self.item={};self.items=[];self.root=None
    def start(self,tag,attributes):
        self.depth+=1
        if self.root is None:self.root=tag
        if tag=='item':self.item_depth=self.depth;self.item={}
        elif self.item_depth and self.depth==self.item_depth+1 and tag in self.fields:
            self.field=tag;self.parts=[]
    def data(self,text):
        if self.field:self.parts.append(text)
    def end(self,tag):
        if self.item_depth and self.depth==self.item_depth+1 and self.field==tag:
            self.item[tag]=''.join(self.parts);self.field=None;self.parts=[]
        if tag=='item':self.items.append(self.item);self.item_depth=None
        self.depth-=1
    def close(self):
        if self.root!='rss' or not self.items:
            raise ValueError('toms_rss_contract_changed')
        return '<rss><channel>'+''.join('<item>'+''.join('<'+k+'>'+escape(v)+'</'+k+'>' for k,v in row.items())+'</item>' for row in self.items)+'</channel></rss>'


def parser():
    return etree.XMLParser(target=FeedFields(),resolve_entities=False,no_network=True,load_dtd=False)
