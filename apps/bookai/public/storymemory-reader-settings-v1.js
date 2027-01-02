(function(){
  var KEY='storymemory.readerSettings.v1';
  var DEFAULTS={version:1,font:'noto-sans-kr',fontSize:'base',lineHeight:'relaxed',theme:'default',englishMode:'compact',verseNumbers:true};
  var FONTS={
    'noto-sans-kr':'"Noto Sans KR","Apple SD Gothic Neo","Malgun Gothic",system-ui,sans-serif',
    'pretendard-system':'"Pretendard","Noto Sans KR","Apple SD Gothic Neo","Malgun Gothic",system-ui,sans-serif',
    'serif':'"Noto Serif KR","Source Han Serif KR",Georgia,"Times New Roman",serif'};
  var ENUM={font:['noto-sans-kr','pretendard-system','serif'],fontSize:['sm','base','lg','xl'],lineHeight:['tight','relaxed','loose'],theme:['default','light','sepia','dark','glass'],englishMode:['show','compact','hide']};
  var PAPERS={'default':null,light:'#ffffff',sepia:'#f2e8d5',dark:'#262019'};
  var LABELS={
    font:[['noto-sans-kr','고딕체'],['pretendard-system','기기 글꼴'],['serif','명조체']],
    fontSize:[['sm','작게'],['base','기본'],['lg','크게'],['xl','매우 크게']],
    lineHeight:[['tight','좁게'],['relaxed','기본'],['loose','넓게']],
    englishMode:[['show','한영 함께'],['compact','영어 작게'],['hide','한글만']],
    verseNumbers:[[true,'표시'],[false,'숨김']]};
  function sanitize(raw){
    var s={};
    if(!raw||typeof raw!=='object'||raw.version!==1)return null;
    for(var k in DEFAULTS){
      if(k==='version')continue;
      if(k==='verseNumbers'){s[k]=(raw[k]===false)?false:true;continue;}
      s[k]=(ENUM[k]&&ENUM[k].indexOf(raw[k])>=0)?raw[k]:DEFAULTS[k];
    }
    s.version=1;return s;
  }
  function load(){
    try{var raw=BookAIStorage.getItem(KEY);if(!raw)return null;return sanitize(JSON.parse(raw));}
    catch(e){try{BookAIStorage.removeItem(KEY);}catch(e2){}return null;}
  }
  // 테마를 고른 직후 새로고침해도 첫 화면이 이전 저장값으로 되돌아가지 않게 한다.
  const pendingTheme='bookai.pendingTheme.v1';
  let revision=0;
  function save(){
    const theme=state.theme;
    const current=++revision;
    try{localStorage.setItem('bookai.bootTheme.v1',theme);}catch(_){}
    try{sessionStorage.setItem(pendingTheme,theme);}catch(_){}
    try{
      BookAIStorage.setItem(KEY,JSON.stringify(state));
      Promise.resolve(window.BookAILocalDB?.flush()).then(()=>{
        if(current===revision&&sessionStorage.getItem(pendingTheme)===theme){
          sessionStorage.removeItem(pendingTheme);
        }
      }).catch(()=>{});
    }catch(_){}
  }
  // #7836: a Korean first visit starts with 한글만; English screens keep the
  // previous compact default. A stored choice always wins over either default.
  function uiLanguage(){
    try{var q=new URLSearchParams(location.search).get('lang');if(q==='en'||q==='ko')return q;}catch(_){}
    return String(document.documentElement.lang||'ko').slice(0,2).toLowerCase()==='en'?'en':'ko';
  }
  function defaultSettings(){
    var d=JSON.parse(JSON.stringify(DEFAULTS));
    if(uiLanguage()==='ko')d.englishMode='hide';
    return d;
  }
  var state=load()||defaultSettings();
  try{
    const pending=sessionStorage.getItem(pendingTheme);
    if(ENUM.theme.includes(pending)){
      state.theme=pending;
      save();
    }
  }catch(_){}
  function apply(){
    /* #10601 글자 크기·줄 간격이 바뀌어 본문 배치가 달라지면, 바뀌기 전 맨 위 절로 다시 맞춘다. */
    var runtime=window.StoryMemoryReaderViewRuntimeV1;
    var keepAnchor=runtime&&typeof runtime.flowAnchorBeforeLayoutChange==='function'?runtime.flowAnchorBeforeLayoutChange():null;
    var root=document.documentElement,body=document.body;
    root.style.setProperty('--font-bible',FONTS[state.font]);
    if(state.font==='serif'&&!document.getElementById('sm-serif-font-link')){
      var l=document.createElement('link');l.id='sm-serif-font-link';l.rel='stylesheet';
      l.href='https://fonts.googleapis.com/css2?family=Noto+Serif+KR:wght@400;600&display=swap';
      document.head.appendChild(l);
    }
    body.classList.toggle('smr-fs-sm',state.fontSize==='sm');
    body.classList.toggle('smr-fs-lg',state.fontSize==='lg');
    body.classList.toggle('smr-fs-xl',state.fontSize==='xl');
    body.classList.toggle('smr-lh-tight',state.lineHeight==='tight');
    body.classList.toggle('smr-lh-loose',state.lineHeight==='loose');
    body.classList.toggle('smr-en-compact',state.englishMode==='compact');
    body.classList.toggle('smr-en-hide',state.englishMode==='hide');
    body.classList.toggle('smr-vn-hide',state.verseNumbers===false);
    body.classList.remove('smr-theme-light','smr-theme-sepia','smr-theme-dark','smr-theme-glass');
    if(state.theme!=='default')body.classList.add('smr-theme-'+state.theme);
    try{localStorage.setItem('bookai.bootTheme.v1',state.theme);}catch(e){}
    var paper=PAPERS[state.theme];
    if(paper)root.style.setProperty('--reader-paper',paper);
    else root.style.removeProperty('--reader-paper');
    if(keepAnchor&&typeof runtime.flowReanchorAfterLayoutChange==='function')runtime.flowReanchorAfterLayoutChange(keepAnchor);
    syncPanel();
  }
  function segRow(label,field){
    var row=document.createElement('div');row.className='srsg-row';
    var lb=document.createElement('div');lb.className='srsg-label';lb.id='srsg-label-'+field;lb.textContent=label;row.appendChild(lb);
    var seg=document.createElement('div');seg.className='srsg-seg';seg.dataset.field=field;seg.setAttribute('role','group');seg.setAttribute('aria-labelledby',lb.id);
    LABELS[field].forEach(function(opt){
      var b=document.createElement('button');b.type='button';b.dataset.value=String(opt[0]);b.textContent=opt[1];
      b.setAttribute('aria-pressed',String(state[field]===opt[0]));
      b.onclick=function(){state[field]=opt[0];save();apply();};
      seg.appendChild(b);
    });
    row.appendChild(seg);return row;
  }
  /* #7837: 이름만으로 뜻을 알기 어려운 항목에는 한 줄 설명을 붙인다. */
  function noteRow(row,text){
    var n=document.createElement('small');n.className='srsg-desc';n.textContent=text;
    row.appendChild(n);return row;
  }
  function readingModeOption(opt){
    var b=document.createElement('button');b.type='button';b.dataset.value=opt[0];
    var lb=document.createElement('span');lb.className='srsg-opt-lb';lb.textContent=opt[1];
    var nt=document.createElement('small');nt.className='srsg-opt-note';nt.textContent=opt[2];
    b.append(lb,nt);return b;
  }
  function themeRow(){
    var row=document.createElement('div');row.className='srsg-row';
    var lb=document.createElement('div');lb.className='srsg-label';lb.id='srsg-label-theme';lb.textContent='읽기 화면 테마';row.appendChild(lb);
    var seg=document.createElement('div');seg.className='srsg-sw';seg.dataset.field='theme';seg.setAttribute('role','group');seg.setAttribute('aria-labelledby',lb.id);
    [['default','기본','#fffdf8'],['light','밝게','#ffffff'],['sepia','누런 종이','#f2e8d5'],['dark','어둡게','#262019'],['glass','유리','linear-gradient(135deg,rgba(250,247,242,.92),rgba(250,247,242,.4))']].forEach(function(t){
      var b=document.createElement('button');b.type='button';b.dataset.value=t[0];b.title=t[1];b.setAttribute('aria-label',t[1]);
      b.style.background=t[2];
      b.textContent=t[1];
      b.onclick=function(){state.theme=t[0];save();apply();};
      seg.appendChild(b);
    });
    row.appendChild(seg);return row;
  }
  /* 261106 · 읽기 방식(설계 B): 찾아보며 읽기(전체 참고) / 처음 읽어요(순서대로).
     책마다 저장한다(읽기 진행 레코드 규칙 승계). 성경 기본값 찾아보며, 그 외
     작품 기본값 처음 읽어요 — 기본값은 progress 모듈이 정한다. */
  function currentReadingModeWorkKey(){
    var rc=null;
    try{ rc=(window.storyMemoryGetReaderContextV1&&window.storyMemoryGetReaderContextV1())||null; }catch(_){}
    return (rc&&rc.current_work_key)||'bible-web';
  }
  function syncReadingModeRow(){
    if(!panel)return;
    var seg=panel.querySelector('[data-field="readingMode"]');
    if(!seg)return;
    var mode=window.storyMemoryGetReadingModeV1?window.storyMemoryGetReadingModeV1(currentReadingModeWorkKey()):null;
    seg.querySelectorAll('button').forEach(function(b){
      var on=(b.dataset.value===mode);
      b.classList.toggle('on',on);
      b.setAttribute('aria-pressed',String(on));
    });
  }
  function readingModeRow(){
    var row=document.createElement('div');row.className='srsg-row';
    var lb=document.createElement('div');lb.className='srsg-label';lb.id='srsg-label-readingMode';lb.textContent='AI가 답하는 범위';row.appendChild(lb);
    var seg=document.createElement('div');seg.className='srsg-seg';seg.dataset.field='readingMode';seg.setAttribute('role','group');seg.setAttribute('aria-labelledby',lb.id);
    [['browse','전체에서 답하기','어느 장이든 먼저 펼쳐 볼 수 있고, AI도 전체 내용을 참고합니다.'],
     ['first_read','읽은 곳까지만 답하기','읽은 곳까지만 넘기고, AI는 아직 안 읽은 내용을 접어 둡니다.']].forEach(function(opt){
      var b=readingModeOption(opt);
      b.onclick=function(){
        if(window.storyMemorySetReadingModeV1)window.storyMemorySetReadingModeV1(currentReadingModeWorkKey(),opt[0]);
        syncReadingModeRow();
      };
      seg.appendChild(b);
    });
    row.appendChild(seg);return row;
  }
  function syncViewModeRow(){
    if(!panel)return;
    var seg=panel.querySelector('[data-field="viewMode"]');
    if(!seg)return;
    var mode='page';
    try{if(typeof readerViewMode==='string'&&readerViewMode==='flow')mode='flow';}catch(_){}
    seg.querySelectorAll('button').forEach(function(b){
      var on=(b.dataset.value===mode);
      b.classList.toggle('on',on);
      b.setAttribute('aria-pressed',String(on));
    });
  }
  function viewModeRow(){
    var row=document.createElement('div');row.className='srsg-row';
    var lb=document.createElement('div');lb.className='srsg-label';lb.id='srsg-label-viewMode';lb.textContent='보기 방식';row.appendChild(lb);
    var seg=document.createElement('div');seg.className='srsg-seg';seg.dataset.field='viewMode';seg.setAttribute('role','group');seg.setAttribute('aria-labelledby',lb.id);
    [['page','쪽 보기'],['flow','이어 보기']].forEach(function(opt){
      var b=document.createElement('button');b.type='button';b.dataset.value=opt[0];b.textContent=opt[1];b.setAttribute('aria-pressed','false');
      b.onclick=function(){
        BookAIStorage.setItem('storymemory.viewDefault.v1',opt[0]);
        if(typeof applyReaderViewMode==='function')applyReaderViewMode(opt[0]);
        syncViewModeRow();
      };
      seg.appendChild(b);
    });
    row.appendChild(seg);
    noteRow(row,'이어 보기는 아래로 내려 가며 읽습니다.');
    return row;
  }
  var panel=null;
  function syncPanel(){
    if(!panel)return;
    panel.querySelectorAll('.srsg-seg,.srsg-sw').forEach(function(seg){
      var field=seg.dataset.field;
      if(field==='readingMode'||field==='viewMode')return;
      seg.querySelectorAll('button').forEach(function(b){
        var v=b.dataset.value;
        if(field==='verseNumbers')v=(v==='true');
        var on=(state[field]===v);
        b.classList.toggle('on',on);
        b.setAttribute('aria-pressed',String(on));
      });
    });
    syncReadingModeRow();
    syncViewModeRow();
  }
  function buildUI(){
    var stage=document.querySelector('#reader .reader-stage')||document.getElementById('reader');
    if(!stage)return;
    if(stage.querySelector('.srsg-btn'))return;
    var gear=document.createElement('button');
    gear.type='button';gear.className='srsg-btn';gear.title='읽기 설정';gear.setAttribute('aria-label','읽기 설정');gear.setAttribute('aria-controls','smReaderSettingsPanel');gear.setAttribute('aria-expanded','false');
    gear.textContent='⚙';
    panel=document.createElement('div');panel.id='smReaderSettingsPanel';panel.className='srsg-panel';panel.setAttribute('role','dialog');panel.setAttribute('aria-label','읽기 설정');
    var head=document.createElement('div');head.className='srsg-head';
    var hb=document.createElement('b');hb.textContent='읽기 설정';
    var hx=document.createElement('button');hx.type='button';hx.className='srsg-x';hx.setAttribute('aria-label','설정 닫기');hx.textContent='×';
    function closeSettings(restoreFocus){
      document.body.classList.remove('smr-open');
      gear.setAttribute('aria-expanded','false');
      if(restoreFocus){var trigger=document.getElementById('smalOverflowBtn');if(trigger)trigger.focus();}
    }
    hx.onclick=function(){closeSettings(true);};
    head.appendChild(hb);head.appendChild(hx);panel.appendChild(head);
    panel.appendChild(segRow('글꼴','font'));
    panel.appendChild(segRow('글자 크기','fontSize'));
    panel.appendChild(viewModeRow());
    panel.appendChild(noteRow(segRow('줄 사이','lineHeight'),'본문 줄 사이를 넓게 또는 좁게 조절합니다.'));
    panel.appendChild(themeRow());
    panel.appendChild(noteRow(segRow('영어 함께 보기','englishMode'),'본문 아래에 영어 원문을 함께 보여 줍니다. 기본은 한글만이라 영어를 숨깁니다.'));
    panel.appendChild(segRow('절 번호','verseNumbers'));
    panel.appendChild(readingModeRow());
    var reset=document.createElement('button');reset.type='button';reset.className='srsg-reset';reset.textContent='기본값으로 초기화';
    reset.onclick=function(){
      revision++;
      state=defaultSettings();
      try{sessionStorage.removeItem(pendingTheme);}catch(_){}
      try{BookAIStorage.removeItem(KEY);}catch(_){}
      apply();
    };
    panel.appendChild(reset);
    gear.onclick=function(e){
      e.stopPropagation();
      var opening=!document.body.classList.contains('smr-open');
      document.body.classList.toggle('smr-open',opening);
      gear.setAttribute('aria-expanded',String(opening));
      if(opening){syncReadingModeRow();syncViewModeRow();hx.focus();}
    };
    panel.addEventListener('keydown',function(e){
      if(e.key==='Escape'){e.preventDefault();e.stopPropagation();closeSettings(true);}
    });
    panel.addEventListener('click',function(e){e.stopPropagation();});
    document.addEventListener('click',function(){document.body.classList.remove('smr-open');gear.setAttribute('aria-expanded','false');});
    /* B61 #1936 D: bottom-right consolidation — single overflow toggle replaces the
       five always-visible controls (gear + 4 smal-dock buttons from
       storymemory-annotation-ui-v1.js, which must stay byte-identical per the #1895
       hash pin). All five actions live in the menu; existing onclick handlers are
       reused verbatim (dock nodes reparented, gear wrapped for menu-close only).
       No new control framework, no new state store. Menu z:62 clears .srsg-panel
       (z:61); max-height/overflow reuse the .srsg-panel pattern. */
    var ovBtn=document.createElement('button');
    ovBtn.type='button';ovBtn.id='smalOverflowBtn';ovBtn.className='smal-overflow-btn';
    ovBtn.textContent='⋯';ovBtn.title='읽기 도구 더보기';ovBtn.setAttribute('aria-label','읽기 도구 더보기');
    ovBtn.setAttribute('aria-haspopup','true');ovBtn.setAttribute('aria-expanded','false');
    var ovMenu=document.createElement('div');
    ovMenu.id='smalOverflowMenu';ovMenu.className='smal-overflow-menu';
    ovMenu.setAttribute('role','menu');ovMenu.setAttribute('aria-label','읽기 도구');
    function smOvRow(b,icon,label){
      b.classList.add('smal-ov-item');
      b.innerHTML='';
      var ic=document.createElement('span');ic.className='smal-ov-ic';ic.textContent=icon;ic.setAttribute('aria-hidden','true');
      var lb=document.createElement('span');lb.className='smal-ov-lb';lb.textContent=label;
      b.append(ic,lb);return b;
    }
    function smOvClose(refocus){
      if(!document.body.classList.contains('smal-overflow-open'))return;
      document.body.classList.remove('smal-overflow-open');
      ovBtn.setAttribute('aria-expanded','false');
      if(refocus!==false){
        var a=document.activeElement;
        if(!a||a===document.body||ovMenu.contains(a))ovBtn.focus();
      }
    }
    function smOvOpen(){
      document.body.classList.add('smal-overflow-open');
      ovBtn.setAttribute('aria-expanded','true');
      var f=ovMenu.querySelector('button:not(:disabled)');if(f)f.focus();
    }
    ovBtn.onclick=function(){
      if(document.body.classList.contains('smal-overflow-open'))smOvClose(false);
      else smOvOpen();
    };
    /* Non-gear selections bubble here and close the menu; the gear stops
       propagation in its own (reused) handler and closes explicitly. */
    ovMenu.addEventListener('click',function(e){
      var t=e.target&&e.target.closest?e.target.closest('button'):null;
      if(!t||!ovMenu.contains(t))return;
      if(t.classList.contains('srsg-btn'))return;
      document.body.classList.remove('smal-overflow-open');
      ovBtn.setAttribute('aria-expanded','false');
      var tag=(document.activeElement||{}).tagName;
      if(tag!=='INPUT'&&tag!=='TEXTAREA')ovBtn.focus();
    });
    document.addEventListener('click',function(e){
      if(!document.body.classList.contains('smal-overflow-open'))return;
      if(ovMenu.contains(e.target)||e.target===ovBtn||ovBtn.contains(e.target))return;
      smOvClose(false);
    });
    document.addEventListener('keydown',function(e){
      if(e.key==='Escape'&&document.body.classList.contains('smal-overflow-open')){smOvClose();return;}
      if(!document.body.classList.contains('smal-overflow-open'))return;
      var items=Array.prototype.slice.call(ovMenu.querySelectorAll('button:not(:disabled)'));
      if(!items.length)return;
      var ix=items.indexOf(document.activeElement);
      if(e.key==='ArrowDown'){e.preventDefault();(items[ix+1]||items[0]).focus();}
      else if(e.key==='ArrowUp'){e.preventDefault();(items[ix-1]||items[items.length-1]).focus();}
      else if(e.key==='Home'){e.preventDefault();items[0].focus();}
      else if(e.key==='End'){e.preventDefault();items[items.length-1].focus();}
      else if(e.key==='Tab'){
        var first=items[0],last=items[items.length-1];
        if(e.shiftKey&&document.activeElement===first){e.preventDefault();last.focus();}
        else if(!e.shiftKey&&document.activeElement===last){e.preventDefault();first.focus();}
      }
    });
    /* Adopt the gear now (owned here); the four dock buttons are adopted once the
       annotation module has built them (it runs after this module). Nodes keep
       their ids, aria state and onclick handlers. */
    smOvRow(gear,'⚙','읽기 설정');
    var smOvGear0=gear.onclick;
    gear.onclick=function(e){if(smOvGear0)smOvGear0.call(this,e);smOvClose(false);};
    ovMenu.appendChild(gear);
    var smOvTries=0;
    function smOvAdopt(){
      var bk=document.getElementById('smalBookmarkBtn');
      var er=document.getElementById('smalEraseBtn');
      var un=document.getElementById('smalUndoBtn');
      var ai=document.getElementById('smalAiBtn');
      if(!(bk&&er&&un&&ai)){if(++smOvTries<20)setTimeout(smOvAdopt,50);return;}
      smOvRow(bk,'🔖','책갈피');smOvRow(er,'🧽','지우개 모드');
      smOvRow(un,'↶','실행 취소');smOvRow(ai,'✦','AI 질문');
      ovMenu.append(bk,er,un,gear,ai,feedback);
      /* #8804: 의견 보내기 항목은 이 목록 하나뿐이다(중복 표시 방지). */
      ovMenu.querySelectorAll('.bookai-feedback-menu-item').forEach(function(node,i){if(i>0)node.remove();});
      ovMenu.dataset.done='1';
    }
    var feedback=document.createElement('button');
    feedback.type='button';feedback.className='bookai-feedback-menu-item';
    smOvRow(feedback,'✉','의견 보내기');
    feedback.addEventListener('click',function(){
      smOvClose(false);
      var trigger=document.getElementById('bookaiFeedbackOpen');
      if(trigger)trigger.click();
    });
    setTimeout(smOvAdopt,0);
    stage.appendChild(ovBtn);stage.appendChild(ovMenu);stage.appendChild(panel);
    syncPanel();
  }
  function init(){buildUI();apply();window.__smReaderSettingsV1={version:'1',key:KEY,defaults:defaultSettings(),get:function(){return JSON.parse(JSON.stringify(state));},apply:apply,
    setTheme:function(name){
      if(['default','light','sepia','dark','glass'].indexOf(name)<0)return false;
      state.theme=name;save();apply();return true;
    },
    /* #8804: 서재·오늘 ⋯ 메뉴에서도 테마를 바꿀 수 있게 한다(읽기 설정과 같은 저장소). */
    openThemePicker:function(anchor){
      var old=document.getElementById('smThemePicker');if(old)old.remove();
      var pick=document.createElement('div');pick.id='smThemePicker';pick.className='sm-theme-picker';pick.setAttribute('role','menu');pick.setAttribute('aria-label','읽기 화면 테마');
      var current=state.theme;
      [['default','기본'],['light','밝게'],['sepia','누런 종이'],['dark','어둡게'],['glass','유리']].forEach(function(t){
        var b=document.createElement('button');b.type='button';b.setAttribute('role','menuitemradio');
        b.setAttribute('aria-checked',String(current===t[0]));b.textContent=t[1];
        if(current===t[0])b.classList.add('on');
        b.onclick=function(){window.__smReaderSettingsV1.setTheme(t[0]);pick.remove();};
        pick.appendChild(b);
      });
      anchor.parentNode.appendChild(pick);
      var close=function(event){if(!pick.contains(event.target)&&event.target!==anchor&&!anchor.contains(event.target))pick.remove();};
      document.addEventListener('click',close);
      document.addEventListener('keydown',function onEsc(event){if(event.key==='Escape'){pick.remove();document.removeEventListener('keydown',onEsc);}});
      document.addEventListener('click',function once(){document.removeEventListener('click',close);document.removeEventListener('click',once);},{once:true});
      var first=pick.querySelector('button');if(first)first.focus();
      return pick;
    }};}
  if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',init);else init();
})();
