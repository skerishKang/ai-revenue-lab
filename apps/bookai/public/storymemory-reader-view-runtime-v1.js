/* B61 #1337 R4 CENTRAL PREP/HOLD — behavior-preserving Reader view runtime extraction. */
(function(g){
  'use strict';
  function flowActiveSection(inner){
    const sections=[...document.querySelectorAll('.reader-flow-section')];
    if(!sections.length)return -1;
    const max=Math.max(0,inner.scrollHeight-inner.clientHeight);
    /* 끝까지 내렸으면 마지막 쪽이 지금 쪽이다. 마지막 쪽이 짧아도
       윗선까지 올라오지 못한다는 이유로 앞 쪽에 머물지 않는다. */
    if(max>0&&inner.scrollTop>=max-1)return sections.length-1;
    const topLine=inner.getBoundingClientRect().top+26;
    for(let i=0;i<sections.length;i++){
      const r=sections[i].getBoundingClientRect();
      if(r.height>0&&r.top<=topLine&&r.bottom>topLine)return i;
    }
    let active=0,best=Infinity;
    sections.forEach((sec,i)=>{
      const d=Math.abs(sec.getBoundingClientRect().top-topLine);
      if(d<best){best=d;active=i}
    });
    return active;
  }

  /* #10601 두 기기 이어 보기: scrollRatio 는 화면 너비가 다르면 다른 절이 된다.
     저장할 때 맨 위에 보이던 절의 locator 와 그 절 안의 위치(0~1), 본문 배치를 함께
     남기고, 여는 쪽 배치가 다르면 그 절을 찾아 절 안의 위치까지 맞춰 연다.
     절의 위치는 스크롤마다 다시 재지 않는다. 본문 배치가 그대로면 한 번 잰 값을
     그대로 쓰고, 배치가 바뀔 때만 다시 잰다. */
  /* 0~1 비율을 그 안으로만 붙든다. 사용 한도가 아니라 위치 비율의 범위다. */
  function clampRatio(value){
    const n=Number(value);
    if(!Number.isFinite(n))return 0;
    return n<0?0:(n>1?1:n);
  }
  const FLOW_TOP_LINE_PX=26;
  const ANCHOR_TOLERANCE_PX=4;
  let flowAnchorCache=null;
  /* 열기만 했을 때 지키는 저장 절과, 마지막으로 잡아 둔 맨 위 절. */
  let flowAnchorHold=null;
  let flowLastAnchor=null;

  function flowScrollPair(){
    const inner=document.querySelector('.paper-inner');
    const body=document.getElementById('readerPageBody');
    return inner&&body?{inner,body}:null;
  }

  function flowAnchorNodes(pair){
    const {inner,body}=pair;
    const signature=[inner.scrollHeight,inner.clientWidth,inner.clientHeight].join(':');
    if(flowAnchorCache&&flowAnchorCache.signature===signature&&flowAnchorCache.body===body)return flowAnchorCache;
    const innerTop=inner.getBoundingClientRect().top;
    const nodes=[];
    body.querySelectorAll('[data-source-locator]').forEach(el=>{
      const r=el.getBoundingClientRect();
      if(!(r.height>0))return;
      const locator=el.dataset.sourceLocator||'';
      if(!locator)return;
      nodes.push({locator,top:r.top-innerTop+inner.scrollTop,height:r.height});
    });
    /* 글자 크기·줄 간격처럼 배치를 바꾸는 값은 본문 높이가 아니라 줄 높이로 본다.
       본문 높이는 같은 기기라도 내용 묶음에 따라 달라진다. */
    const first=body.querySelector('[data-source-locator]');
    const lineHeight=first?Number.parseFloat(getComputedStyle(first).lineHeight)||0:0;
    flowAnchorCache={signature,body,nodes,tops:nodes.map(n=>n.top),order:nodes.map(n=>n.top).every((v,i,a)=>i===0||a[i-1]<=v),lineHeight};
    return flowAnchorCache;
  }

  function flowAnchorAtLine(cache,line){
    const nodes=cache.nodes;
    if(!nodes.length)return null;
    let found=-1;
    if(cache.order){
      let lo=0,hi=nodes.length-1;
      while(lo<=hi){const mid=(lo+hi)>>1;if(cache.tops[mid]+nodes[mid].height>line){found=mid;hi=mid-1}else lo=mid+1}
    }else{
      for(let i=0;i<nodes.length;i++)if(nodes[i].top+nodes[i].height>line){found=i;break}
    }
    if(found<0)return null;
    const node=nodes[found];
    return {locator:node.locator,offset:clampRatio((line-node.top)/node.height),node};
  }

  /* 같은 locator 의 조각들이 하나의 문단이다. 화면이 좁으면 한 문단이 여러 조각으로 나뉜다.
     조각 안의 위치가 아니라 문단 전체(조각 높이의 합, 조각 사이 빈칸은 넣지 않음) 안의 위치를 잰다. */
  function flowLocatorPieces(cache,locator){
    const pieces=[];
    for(let i=0;i<cache.nodes.length;i++)if(cache.nodes[i].locator===locator)pieces.push(cache.nodes[i]);
    return pieces;
  }
  function flowPiecesHeight(pieces){
    let total=0;
    for(let i=0;i<pieces.length;i++)total+=pieces[i].height;
    return total;
  }
  /* 조각 하나와 그 안의 위치로 문단 전체 위치를 낸다. */
  function flowPieceToParagraphOffset(pieces,node,within){
    const total=flowPiecesHeight(pieces);
    if(!(total>0))return 0;
    let before=0;
    for(let i=0;i<pieces.length;i++){
      if(pieces[i]===node)break;
      before+=pieces[i].height;
    }
    return clampRatio((before+clampRatio(within)*node.height)/total);
  }
  /* 문단 전체 위치에서 조각 하나와 그 안의 위치를 찾는다. 조각 수가 달라도 맞는다. */
  function flowParagraphOffsetToSpot(pieces,offset){
    const total=flowPiecesHeight(pieces);
    if(!(total>0)||!pieces.length)return null;
    let left=clampRatio(offset)*total;
    for(let i=0;i<pieces.length;i++){
      const node=pieces[i];
      const last=i===pieces.length-1;
      if(left<=node.height||last){
        const within=node.height>0?clampRatio(left/node.height):0;
        return {node,within};
      }
      left-=node.height;
    }
    return null;
  }
  /* 캐시만 보고 문단 전체 기준 위치를 낸다. 스크롤 중에 다시 재지 않는다. */
  function flowAnchorForLine(cache,line){
    const hit=flowAnchorAtLine(cache,line);
    if(!hit)return null;
    const pieces=flowLocatorPieces(cache,hit.locator);
    const within=clampRatio((line-hit.node.top)/hit.node.height);
    return {locator:hit.locator,offset:flowPieceToParagraphOffset(pieces,hit.node,within),node:hit.node,pieces:pieces.length};
  }

  function flowAnchorSnapshot(){
    if(!document.getElementById('reader')?.classList.contains('active'))return null;
    const pair=flowScrollPair();
    if(!pair)return null;
    const {inner}=pair;
    const hit=flowAnchorForLine(flowAnchorNodes(pair),inner.scrollTop+FLOW_TOP_LINE_PX);
    if(!hit)return null;
    flowLastAnchor={locator:hit.locator,offset:hit.offset};
    const layout={height:inner.scrollHeight,width:inner.clientWidth,viewport:inner.clientHeight,lineHeight:flowAnchorNodes(pair).lineHeight||0};
    /* #10601 연다는 이유만으로 저장한 절이 이 기기의 맨 위 절로 바뀌지 않는다.
       사람이 스크롤해 비율이 달라지기 전에는 처음 저장한 절과 그 절 안의 위치를 그대로 둔다.
       본문 배치 세 칸은 지금 기기의 값을 쓴다. */
    const hold=flowAnchorHold;
    if(hold&&hold.locator&&Math.abs(flowRatioNow(inner)-hold.ratio)<=0.0005){
      return {locator:hold.locator,offset:hold.offset,height:layout.height,width:layout.width,viewport:layout.viewport,lineHeight:layout.lineHeight};
    }
    return {
      locator:hit.locator,
      offset:Number(hit.offset.toFixed(4)),
      height:layout.height,
      width:layout.width,
      viewport:layout.viewport,
      lineHeight:layout.lineHeight
    };
  }

  function flowAnchorTarget(inner,anchor){
    if(!anchor||!anchor.locator)return null;
    const pair=flowScrollPair();
    if(!pair)return null;
    const now=flowAnchorNodes(pair);
    /* 배치가 같은지는 보이는 너비·높이와 줄 높이로 본다. 본문 전체 높이는 같은 기기라도 내용 묶음에 따라 달라진다. */
    const same=Math.abs(inner.clientWidth-Number(anchor.width))<=ANCHOR_TOLERANCE_PX
      &&Math.abs(inner.clientHeight-Number(anchor.viewport))<=ANCHOR_TOLERANCE_PX
      &&Math.abs(now.lineHeight-Number(anchor.lineHeight||0))<=1;
    /* 배치가 저장할 때와 같으면 지금처럼 scrollRatio 로 연다. */
    if(same)return null;
    /* 같은 locator 조각을 모두 모아 문단 전체 위치로 맞는 조각을 찾는다. 조각 수가 달라도 맞는다. */
    const pieces=flowLocatorPieces(now,anchor.locator);
    if(!pieces.length)return null;
    const spot=flowParagraphOffsetToSpot(pieces,Number(anchor.offset));
    /* 절을 못 찾거나 새 칸이 없는 옛 기록이면 scrollRatio 로 연다. */
    if(!spot)return null;
    const max=Math.max(0,inner.scrollHeight-inner.clientHeight);
    return Math.max(0,Math.min(max,spot.node.top+spot.node.height*spot.within-FLOW_TOP_LINE_PX));
  }

  function flowRatioNow(inner){
    const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
    return clampRatio(inner.scrollTop/max);
  }

  function flowSetScrollTop(inner,value){
    const previous=inner.style.scrollBehavior;
    inner.style.scrollBehavior='auto';
    inner.scrollTop=value;
    void inner.offsetHeight;
    inner.style.scrollBehavior=previous;
  }

  /* #10601 읽는 중에 글자 크기·줄 간격 같은 읽기 설정이나 창 크기·방향이 바뀌면,
     바뀌기 전 맨 위 절과 그 절 안의 위치로 다시 맞춘다. 밀린 자리가 먼저 저장되지
     않도록 바뀌는 순간 같은 차례에 다시 맞춘다. 쪽 보기는 건드리지 않는다. */
  function flowAnchorBeforeLayoutChange(){
    if(typeof readerViewMode==='string'&&readerViewMode!=='flow')return null;
    if(!document.getElementById('reader')?.classList.contains('active'))return null;
    const pair=flowScrollPair();
    if(!pair)return null;
    const inner=pair.inner;
    const sig=[inner.scrollHeight,inner.clientWidth,inner.clientHeight].join(':');
    const cache=flowAnchorCache&&flowAnchorCache.body===pair.body?flowAnchorCache:null;
    /* 창 크기·방향은 배치가 이미 바뀐 뒤에 통보된다. 그때는 바뀌기 전에 잡아 둔 맨 위 절을 쓴다. */
    if(cache&&cache.signature!==sig&&flowLastAnchor)return {locator:flowLastAnchor.locator,offset:flowLastAnchor.offset};
    const use=cache||flowAnchorNodes(pair);
    const hit=flowAnchorForLine(use,inner.scrollTop+FLOW_TOP_LINE_PX);
    return hit?{locator:hit.locator,offset:hit.offset}:null;
  }

  function flowReanchorAfterLayoutChange(anchor){
    if(!anchor||!anchor.locator)return false;
    if(typeof readerViewMode==='string'&&readerViewMode!=='flow')return false;
    if(!document.getElementById('reader')?.classList.contains('active'))return false;
    const pair=flowScrollPair();
    if(!pair)return false;
    const inner=pair.inner;
    flowAnchorCache=null;
    const cache=flowAnchorNodes(pair);
    const pieces=flowLocatorPieces(cache,anchor.locator);
    if(!pieces.length)return false;
    const raw=Number(anchor.offset);
    const spot=flowParagraphOffsetToSpot(pieces,Number.isFinite(raw)?(raw<0?0:(raw>1?1:raw)):0);
    if(!spot)return false;
    const max=Math.max(0,inner.scrollHeight-inner.clientHeight);
    const wanted=spot.node.top+spot.node.height*spot.within-FLOW_TOP_LINE_PX;
    flowSetScrollTop(inner,wanted<0?0:(wanted>max?max:wanted));
    return true;
  }

  /* 절로 연 경우, 이 기기에서 실제로 열린 비율을 '사람이 옮겼는지'의 기준으로 삼는다. */
  function flowSyncResumePreserve(ratio){
    if(!Number.isFinite(ratio))return;
    try{
      const preserve=typeof __smFlowResumePreserve!=='undefined'?__smFlowResumePreserve:null;
      if(preserve)preserve.ratio=clampRatio(ratio);
    }catch(_){}
  }

  const api={
    flowAnchorSnapshot: function(){return flowAnchorSnapshot()},
    flowAnchorBeforeLayoutChange: function(){return flowAnchorBeforeLayoutChange()},
    flowReanchorAfterLayoutChange: function(anchor){return flowReanchorAfterLayoutChange(anchor)},

    readerProgressStorageKey: function(){
 return 'storymemory.readerProgress.'+encodeURIComponent(__smCurrentReaderLabel);
},
    readStoredReaderProgress: function(){
 try{
   const p=JSON.parse(BookAIStorage.getItem(readerProgressStorageKey())||'{}');
   return p&&typeof p==='object'?p:{};
 }catch(_){return {}}
},
    saveReaderProgress: function(extra={}){
 if(typeof __smHydratingSession!=='undefined'&&__smHydratingSession)return;
 if(!document.getElementById('reader')?.classList.contains('active'))return;
 const inner=document.querySelector('.paper-inner');
 const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
 const payload={
   mode:readerViewMode,
   page:readerPageIndex,
   scrollRatio:readerViewMode==='flow'?Math.max(0,Math.min(1,inner.scrollTop/max)):0,
   context:__smCurrentReaderLabel,
   updatedAt:Date.now(),
   ...extra
 };
 if(readerViewMode==='flow'){
   const anchor=flowAnchorSnapshot();
   if(anchor){
     /* 들어온 값이 있으면 그 절을 지킨다. 연다는 이유만으로 맨 위 절이 바뀌면 안 된다. */
     if(!payload.flowAnchorLocator)payload.flowAnchorLocator=anchor.locator;
     if(!Number.isFinite(Number(payload.flowAnchorOffset)))payload.flowAnchorOffset=anchor.offset;
     payload.flowLayoutHeight=anchor.height;
     payload.flowLayoutWidth=anchor.width;
     payload.flowLayoutViewport=anchor.viewport;
     payload.flowLineHeight=anchor.lineHeight;
   }
 }
 try{BookAIStorage.setItem(readerProgressStorageKey(),JSON.stringify(payload))}catch(_){}
 if(typeof scheduleUnifiedPersist==='function')scheduleUnifiedPersist();
},
    syncReaderViewButtons: function(){
 document.querySelectorAll('[data-reader-view]').forEach(b=>b.classList.toggle('on',b.dataset.readerView===readerViewMode));
 document.getElementById('reader').classList.toggle('flow-mode',readerViewMode==='flow');
},
    flowSectionMarkup: function(html,index){
 return `<section class="reader-flow-section" data-flow-page="${index}">${html}</section>`;
},
    renderFlowReader: function({restoreRatio=null,focusPage=null,restoreAnchor=null,onRestored=null}={}){
 let anchorApplied=false;
 const body=document.getElementById('readerPageBody');
 const inner=document.querySelector('.paper-inner');
 /* 본문을 다시 그리면 절 위치를 다시 잰다. */
 flowAnchorCache=null;
 flowLastAnchor=null;
 body.innerHTML=READER_PAGES.map(flowSectionMarkup).join('');
 /* 흐름에서는 출처 줄을 장 끝에 한 번만 남기고, 읽던 위치 복원용
    data-flow-page 구간은 그대로 유지한다. */
 const sourceNotes=[...body.querySelectorAll('.reader-flow-section .sm-verified-source-note')];
 const source=sourceNotes[sourceNotes.length-1];
 sourceNotes.forEach(note=>note.remove());
 if(source){
   source.classList.add('reader-flow-source');
   source.querySelector('.sm-reader-source-page-index')?.remove();
   body.append(source);
 }
 wireReaderEntityInteractions();
 renderContextualQuestions();
 document.getElementById('readerPageCount').textContent='흐름 · '+(readerPageIndex+1)+' / '+READER_PAGES.length;
 document.getElementById('pageTurnPrev').disabled=true;
 document.getElementById('pageTurnNext').disabled=true;
 syncReaderViewButtons();
  restoreCurrentAnnotations();

  requestAnimationFrame(()=>{
    if(focusPage===0){
      /* 장을 열면 제목·장 칩·검색 상자가 먼저 보이게 한다. */
      const previous=inner.style.scrollBehavior;
      inner.style.scrollBehavior='auto';
      inner.scrollTop=0;
      void inner.offsetHeight;
      inner.style.scrollBehavior=previous;
    }else if(focusPage!==null){
      const previous=inner.style.scrollBehavior;
      inner.style.scrollBehavior='auto';
      body.querySelector(`[data-flow-page="${focusPage}"]`)?.scrollIntoView({block:'start'});
      void inner.offsetHeight;
      inner.style.scrollBehavior=previous;
    }else if(restoreAnchor||Number.isFinite(restoreRatio)){
      /* #10601 배치가 다르면 저장한 절로, 같으면 지금처럼 비율로 연다. */
      const anchorTarget=restoreAnchor?flowAnchorTarget(inner,restoreAnchor):null;
      if(anchorTarget!==null){
        flowSetScrollTop(inner,anchorTarget);
        anchorApplied=true;
      }else if(Number.isFinite(restoreRatio)){
        const max=Math.max(0,inner.scrollHeight-inner.clientHeight);
        flowSetScrollTop(inner,max*restoreRatio);
      }
    }
    if(restoreAnchor&&restoreAnchor.locator){
      /* 이어 보기로 연 직후, 사람이 스크롤하지 않았으면 저장한 절을 그대로 지킨다. */
      const heldOffset=Number(restoreAnchor.offset);
      flowAnchorHold={locator:String(restoreAnchor.locator),offset:Number.isFinite(heldOffset)?(heldOffset<0?0:(heldOffset>1?1:heldOffset)):0,ratio:flowRatioNow(inner)};
    }else{
      flowAnchorHold=null;
    }
    if(anchorApplied)flowSyncResumePreserve(flowRatioNow(inner));
    updateFlowProgress();
    try{ if(window.storyMemorySyncVisibleToProgressV1) window.storyMemorySyncVisibleToProgressV1(); }catch(_){}
    if(typeof onRestored==='function'){try{onRestored({ratio:flowRatioNow(inner),anchor:anchorApplied})}catch(_){}}
  });
 },
    updateFlowProgress: function(){
 if(readerViewMode!=='flow')return;
 // A hidden Reader has no reliable layout/scroll geometry. During boot we
 // hydrate its data model while Library is visible, so do not overwrite the
 // persisted Flow position until Reader is actually on screen.
 if(!document.getElementById('reader')?.classList.contains('active'))return;
 const inner=document.querySelector('.paper-inner');
 const max=Math.max(1,inner.scrollHeight-inner.clientHeight);
 const ratio=Math.max(0,Math.min(1,inner.scrollTop/max));
 const active=flowActiveSection(inner);
  readerPageIndex=active>=0?active:readerPageIndex;
  document.getElementById('readerPageCount').textContent='흐름 · '+Math.round(ratio*100)+'%';
  document.documentElement.style.setProperty('--page-progress',(ratio*100)+'%');
  saveReaderProgress({scrollRatio:ratio});
  try{ if(window.storyMemorySyncVisibleToProgressV1) window.storyMemorySyncVisibleToProgressV1(); }catch(_){}
 },
    applyReaderViewMode: function(mode,{restore=false,restoreRatio=null,restoreAnchor=null,onRestored=null}={}){
 if(g&&g.__smPageResumeHold)g.__smPageResumeHold=null;
 readerViewMode=mode==='flow'?'flow':'page';
 syncReaderViewButtons();
 const stored=restore?readStoredReaderProgress():{};
 const explicitRatio=(restoreRatio!==null&&restoreRatio!==undefined&&Number.isFinite(Number(restoreRatio)))?Number(restoreRatio):null;
 const flowRatio=explicitRatio!==null?explicitRatio:(restore&&Number.isFinite(stored.scrollRatio)?stored.scrollRatio:null);
 if(readerViewMode==='flow'){
   renderFlowReader({restoreRatio:flowRatio,restoreAnchor:restore?restoreAnchor:null,focusPage:(flowRatio===null&&!restore&&!restoreAnchor)?readerPageIndex:null,onRestored:typeof onRestored==='function'?onRestored:null});
 }else{
   if(restore&&Number.isFinite(stored.page))readerPageIndex=Math.max(0,Math.min(READER_PAGES.length-1,stored.page));
   renderReaderPage(0);
 }
 // On restore, keep the persisted progress intact until the restored DOM
 // position is actually applied. Otherwise the temporary scrollTop=0
 // would overwrite the saved Flow ratio before requestAnimationFrame runs.
 if(!restore)saveReaderProgress();
},
    renderReaderPage: function(direction=0){
  if(readerViewMode==='flow'){renderFlowReader();return}
  const body=document.getElementById('readerPageBody');
  const paper=document.getElementById('paper');
  body.innerHTML=READER_PAGES[readerPageIndex];
  wireReaderEntityInteractions();
  renderContextualQuestions();
  document.getElementById('readerPageCount').textContent=`페이지 ${readerPageIndex+1} / ${READER_PAGES.length}`;
  document.getElementById('pageEdgeCurrent').textContent=String(readerPageIndex+1).padStart(2,'0');
  document.getElementById('pageEdgeTotal').textContent=String(READER_PAGES.length).padStart(2,'0');
  document.documentElement.style.setProperty('--page-progress',`${((readerPageIndex+1)/READER_PAGES.length)*100}%`);
  document.getElementById('pageTurnPrev').disabled=readerPageIndex===0;
  document.getElementById('pageTurnNext').disabled=readerPageIndex===READER_PAGES.length-1;
  paper.style.setProperty('--page-shift',(direction>=0?14:-14)+'px');
  paper.classList.remove('page-content-changing');
  void paper.offsetWidth;
  paper.classList.add('page-content-changing');
  setTimeout(()=>paper.classList.remove('page-content-changing'),560);
  document.querySelector('.paper-inner').scrollTop=0;
   restoreCurrentAnnotations();
   wireMemoryItems();
   wireSystemMemoryTimeline();
   syncAnnotationStats();
   renderAnnotationMemoryList();
   renderUserMemoryList();
   saveReaderProgress();
   try{ if(window.storyMemorySyncVisibleToProgressV1) window.storyMemorySyncVisibleToProgressV1(); }catch(_){}
 },
    changeReaderPage: function(step){
  const next=Math.max(0,Math.min(READER_PAGES.length-1,readerPageIndex+step));
  if(next===readerPageIndex)return false;
  if(g&&g.__smPageResumeHold)g.__smPageResumeHold=null;
  readerPageIndex=next;
  renderReaderPage(step);
  return true;
},
    animateReaderPageTurn: function(step){
  if(readerViewMode==='flow')return;
  if((step>0&&readerPageIndex>=READER_PAGES.length-1)||(step<0&&readerPageIndex<=0))return;
  const d=step>0?1:-1;
  if(!__smPrepareCurl(d))return;
  const duration=__smCurlSettleMs();
  applyCurl(.015,d);
  requestAnimationFrame(()=>{
    __smSetCurlSettling(true,duration);
    requestAnimationFrame(()=>applyCurl(1,d));
  });
  setTimeout(()=>{
    changeReaderPage(step);
    __smCleanupCurl();
  },duration+35);
}
  };
  g.StoryMemoryReaderViewRuntimeV1=Object.freeze(api);

  /* #10601 창 크기나 휴대폰 방향이 바뀌면 바뀌기 전 맨 위 절로 다시 맞춘다.
     배치가 바뀐 뒤에 오는 사건이라, 바뀌기 전에 재 둔 위치를 기준으로 삼는다. */
  if(typeof g.addEventListener==='function'){
    let pendingAnchor=null;
    const onResize=()=>{
      if(!pendingAnchor)pendingAnchor=flowAnchorBeforeLayoutChange();
      if(!pendingAnchor)return;
      const anchor=pendingAnchor;
      pendingAnchor=null;
      const run=()=>flowReanchorAfterLayoutChange(anchor);
      if(typeof g.requestAnimationFrame==='function')g.requestAnimationFrame(run);
      else run();
    };
    g.addEventListener('resize',onResize);
    g.addEventListener('orientationchange',onResize);
  }
})(window);
