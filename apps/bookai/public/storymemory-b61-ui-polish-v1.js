/* B61 #1715/#1684 · StoryMemory UI polish runtime v1.
   - Safe Markdown subset renderer for Companion answers (#1715 §1):
     escapes first, then transforms only **bold** *em* `code` lists blockquote.
     No raw HTML, no links, no hidden-prompt exposure.
   - Desktop Memory/AI panel state contract (#1684): independent open/close,
     persistent collapsed rails, reader-entry defaults, aria-expanded sync.
   Presentation/state only: no packet, prompt, boundary, route, or corpus change. */
(function(){
'use strict';
var d=document;

function escapeLocal(v){return String(v==null?'':v).replace(/[&<>"']/g,function(m){return({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[m]})}
function inlineMd(s){
  return s
    .replace(/`([^`]+)`/g,function(_,c){return '<code>'+c+'</code>'})
    .replace(/\*\*([^*]+)\*\*/g,function(_,c){return '<strong>'+c+'</strong>'})
    .replace(/(^|[^*])\*([^*\n]+)\*/g,function(_,p,c){return p+'<em>'+c+'</em>'})
    .replace(/(^|\s)_([^_\n]+)_/g,function(_,p,c){return p+'<em>'+c+'</em>'});
}
function isTableLineLocal(l){
  if(!l||l.indexOf('|')<0)return false;
  if(l.charAt(0)==='|'||l.charAt(l.length-1)==='|')return true;
  return /(?:^|\s)\|?\s*:?-{2,}:?\s*\|/.test(l);
}
function splitTableRowLine(line){
  var parts=line.split('|'),rows=[],cur=[];
  for(var i=0;i<parts.length;i++){
    var cell=parts[i].trim();
    if(!cell){if(cur.length){rows.push(cur);cur=[];}continue;}
    cur.push(cell);
  }
  if(cur.length)rows.push(cur);
  return rows;
}
function isSeparatorRow(row){
  if(!row||!row.length)return false;
  for(var i=0;i<row.length;i++)if(!/^:?-{2,}:?$/.test(row[i]))return false;
  return true;
}
function tableCitationLike(cell){return /[0-9]/.test(cell)&&(/[:：]/.test(cell)||/장|절|편|권/.test(cell));}
function tableRowText(cells){
  if(cells.length===1)return cells[0];
  var label=cells[0],rest=cells.slice(1);
  if(rest.length===1)return label+': '+rest[0];
  var last=rest[rest.length-1],middle=rest.slice(0,-1);
  if(tableCitationLike(last))return label+': '+middle.join(', ')+' ('+last+')';
  return label+': '+rest.join(', ');
}
function tableListHtml(rows){
  var filtered=[],hasSep=false,header=null;
  for(var i=0;i<rows.length;i++){
    if(isSeparatorRow(rows[i])){hasSep=true;continue;}
    filtered.push(rows[i]);
  }
  if(!filtered.length)return '';
  var data=filtered;
  if(hasSep&&filtered.length>1){header=filtered[0];data=filtered.slice(1);}
  else if(filtered.length>1&&filtered[0].length===filtered[1].length&&filtered[0].length>=2){header=filtered[0];data=filtered.slice(1);}
  var items=[];
  for(var d=0;d<data.length;d++){
    if(!data[d].length)continue;
    items.push('<li>'+inlineMd(tableRowText(data[d]))+'</li>');
  }
  if(!items.length&&header)items.push('<li>'+inlineMd(header.join(', '))+'</li>');
  if(!items.length)return '';
  return '<ul class="md-table-list">'+items.join('')+'</ul>';
}
function tableHtmlFromLines(tableLines){
  var rows=[];
  for(var i=0;i<tableLines.length;i++){
    var parsed=splitTableRowLine(tableLines[i]);
    for(var j=0;j<parsed.length;j++)rows.push(parsed[j]);
  }
  return tableListHtml(rows);
}
function renderCompanionMarkdown(text){
  var lines=escapeLocal(text).replace(/\r\n/g,'\n').split('\n');
  var out=[],para=[],list=null,quote=[];
  function flushPara(){if(para.length){out.push('<p>'+para.map(function(s){return inlineMd(s)}).join('<br>')+'</p>');para=[]}}
  function flushList(){if(list){out.push('<'+list.t+'>'+list.items.map(function(i){return '<li>'+inlineMd(i)+'</li>'}).join('')+'</'+list.t+'>');list=null}}
  function flushQuote(){if(quote.length){out.push('<blockquote>'+quote.map(function(s){return inlineMd(s)}).join('<br>')+'</blockquote>');quote=[]}}
  function flushAll(){flushPara();flushList();flushQuote()}
  for(var li=0;li<lines.length;li++){
    var raw=lines[li];
    var l=raw.trim();
    if(!l){flushAll();continue}
    if(isTableLineLocal(l)){
      var tableLines=[l];
      while(li+1<lines.length){
        var next=lines[li+1].trim();
        if(!next||!isTableLineLocal(next))break;
        tableLines.push(next);li++;
      }
      var tableHtml=tableHtmlFromLines(tableLines);
      if(tableHtml){flushAll();out.push(tableHtml);continue;}
    }
    var q=l.match(/^&gt;\s?(.*)$/);
    if(q){flushPara();flushList();quote.push(q[1]);continue}
    var ul=l.match(/^(?:[-*]|[•·])\s+(.*)$/);
    if(ul){flushPara();flushQuote();if(!list||list.t!=='ul'){flushList();list={t:'ul',items:[]}}list.items.push(ul[1]);continue}
    var ol=l.match(/^\d+[.)]\s+(.*)$/);
    if(ol){flushPara();flushQuote();if(!list||list.t!=='ol'){flushList();list={t:'ol',items:[]}}list.items.push(ol[1]);continue}
    flushList();flushQuote();para.push(l);
  }
  flushAll();
  return out.join('');
}
window.storyMemoryRenderCompanionMarkdownV1=renderCompanionMarkdown;

function compactMode(){
  try{return __smReaderCompactMode()}catch(_){return innerWidth<=768}
}
function isOpen(name){return d.body.classList.contains(name)}
function syncRailTabs(){
  var mt=d.getElementById('memoryRailTab'),at=d.getElementById('aiRailTab');
  if(mt){mt.setAttribute('aria-expanded',isOpen('memory-open')?'true':'false');mt.setAttribute('aria-label',isOpen('memory-open')?'기억 패널 닫기':'기억 패널 열기')}
  if(at){at.setAttribute('aria-expanded',isOpen('ai-open')?'true':'false');at.setAttribute('aria-label',isOpen('ai-open')?'AI 도우미 패널 닫기':'AI 도우미 패널 열기')}
}
function togglePanel(cls){
  d.body.classList.toggle(cls);
  if(!compactMode()&&cls==='ai-open'&&isOpen('ai-open')){/* independent state: do not close Memory */}
  syncRailTabs();
}
var mt=d.getElementById('memoryRailTab');
if(mt)mt.addEventListener('click',function(){togglePanel('memory-open')});
var at=d.getElementById('aiRailTab');
if(at)at.addEventListener('click',function(){togglePanel('ai-open')});

/* per-panel close: each sheet's × collapses only itself into its rail */
d.querySelectorAll('[data-close-sheet]').forEach(function(b){
  b.onclick=function(){
    if(b.closest('.memory-rail'))d.body.classList.remove('memory-open');
    else if(b.closest('.ai-panel'))d.body.classList.remove('ai-open');
    syncRailTabs();
  };
});

/* #7573 · reader entry opens no panel: the owner reported both panels already
 open on every desktop width, covering the first verse and the title. A panel
 now opens only from the rail tab the reader clicks (bookai-7573-layout-v1.js
 keeps the entry state clear); the rails stay the entry point. */
var wasReader=d.body.classList.contains('reader-mode');
function applyReaderDefaults(){
  if(compactMode())return;
  syncRailTabs();
}
if(d.body.classList.contains('reader-mode'))applyReaderDefaults();
new MutationObserver(function(){
  var isReader=d.body.classList.contains('reader-mode');
  if(isReader&&!wasReader)applyReaderDefaults();
  wasReader=isReader;
}).observe(d.body,{attributes:true,attributeFilter:['class']});
addEventListener('resize',syncRailTabs);
d.addEventListener('keydown',function(e){if(e.key==='Escape')setTimeout(syncRailTabs,0)},true);

/* closeSheets() legacy callers (scrim/pull-down) stay mobile-only paths;
   resync after any external class change. */
new MutationObserver(syncRailTabs).observe(d.body,{attributes:true,attributeFilter:['class']});
syncRailTabs();
window.__smB61UiPolishV1={version:'v1',markdown:'safe-subset',panelContract:'independent-rails'};
})();
