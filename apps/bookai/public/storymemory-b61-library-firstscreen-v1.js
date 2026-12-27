/* StoryMemory B61 #1844 — Library first screen repair (behavior-preserving).
   Moves MOTION and the ORDER action into a quiet ··· overflow menu and
   gives the selected-book CTA a reading-state-aware label.
   No shelf, reader, source-importer, or AI logic is modified. */
(function(){
  'use strict';
  var library=document.getElementById('library');
  if(!library)return;

  /* #1844: keep BOOKS / SOURCES / + in a dedicated shelf-local toolbar.
     The toolbar is intentionally a sibling of .shelf-wrap: source mode hides
     .shelf-wrap, and nesting the switch inside it would make the control vanish. */
  function mountShelfModeSwitch(){
    var switcher=library.querySelector('.source-mode-switch');
    if(!switcher)return false;
    var slot=library.querySelector('.library-shelf-toolbar');
    if(!slot){
      slot=document.createElement('div');
      slot.className='library-shelf-toolbar';
      slot.setAttribute('aria-label','Library view controls');
      library.append(slot);
    }
    if(switcher.parentNode!==slot)slot.append(switcher);
    switcher.dataset.libraryLocal='shelf';
    return true;
  }
  if(!mountShelfModeSwitch()){
    var switchRetries=0;
    var waitSwitch=setInterval(function(){
      if(mountShelfModeSwitch()||++switchRetries>40)clearInterval(waitSwitch);
    },100);
  }

  /* 1. ··· overflow menu: MOTION + shelf ORDER live here, not in primary chrome. */
  var btn=document.createElement('button');
  btn.type='button';btn.id='libOverflow';
  btn.setAttribute('aria-expanded','false');btn.setAttribute('aria-label','서재 설정');
  btn.textContent='···';
  var menu=document.createElement('div');
  menu.className='lib-overflow-menu';menu.id='libOverflowMenu';
  btn.setAttribute('aria-haspopup','true');
  btn.setAttribute('aria-controls','libOverflowMenu');
  library.append(btn,menu);

  function closeMenu(){
    menu.classList.remove('open');
    btn.setAttribute('aria-expanded','false');
  }
  btn.addEventListener('click',function(e){
    e.stopPropagation();
    var open=menu.classList.toggle('open');
    btn.setAttribute('aria-expanded',open?'true':'false');
  });
  document.addEventListener('click',function(e){
    if(menu.classList.contains('open')&&!menu.contains(e.target)&&e.target!==btn)closeMenu();
  });
  document.addEventListener('keydown',function(e){
    if(e.key==='Escape'&&menu.classList.contains('open'))closeMenu();
  });

  var motion=document.getElementById('motionControl');
  var feedback=document.createElement('button');
  feedback.type='button';feedback.className='bookai-feedback-menu-item';
  feedback.textContent='의견 보내기';
  feedback.addEventListener('click',function(){
    closeMenu();
    var trigger=document.getElementById('bookaiFeedbackOpen');
    if(trigger)trigger.click();
  });
  menu.append(feedback);

  /* #8804: 서재 ⋯ 메뉴에서도 테마를 바꾼다(읽기 ⋯ 메뉴의 테마와 같은 저장소). */
  var themeItem=document.createElement('button');
  themeItem.type='button';themeItem.className='sm-library-menu-item sm-library-theme-item';
  themeItem.setAttribute('aria-haspopup','true');
  themeItem.textContent='읽기 화면 테마';
  themeItem.addEventListener('click',function(e){
    e.stopPropagation();
    var api=window.__smReaderSettingsV1;
    if(api&&typeof api.openThemePicker==='function')api.openThemePicker(themeItem);
  });

  /* 기존 계정·속도·순서 단추를 재사용한다. 메뉴 줄은 같은 모양을 유지한다. */
  var menuTries=0;
  function arrangeMenu(){
    var account=document.getElementById('bookaiAccountMenu');
    var order=document.getElementById('libraryOrderToggle');
    var motionToggle=motion&&motion.querySelector('#motionToggle');
    if(!(account&&motion&&order&&motionToggle)){
      if(++menuTries<60)setTimeout(arrangeMenu,100);
      return;
    }
    var motionText=motionToggle.querySelector('span');
    if(motionText)motionText.textContent='책장 넘기는 속도';
    [account,motionToggle,order,themeItem,feedback].forEach(function(el){el.classList.add('sm-library-menu-item');});
    menu.append(account,motion,order,themeItem,feedback);
    if(typeof storyMemorySyncLibraryOrderControl==='function')storyMemorySyncLibraryOrderControl();
    menu.dataset.ready='1';
  }
  arrangeMenu();

  /* 2. Selected-book CTA label follows reading state: NEW / READING / FINISHED. */
  function labelCta(){
    var open=document.getElementById('openBook');
    if(!open)return;
    if(typeof BOOKS==='undefined'||typeof selected==='undefined')return;
    if(typeof storyMemoryBookReadingState!=='function')return;
    var book=BOOKS[selected];
    if(!book)return;
    var s=storyMemoryBookReadingState(book);
    open.textContent=storyMemoryPendingBook(book.title)?'준비 중':
      s.state==='reading'?'계속 읽기':s.state==='complete'?'다시 읽기':'읽기 시작';
    open.dataset.readingState=s.state;
  }
  if(typeof storyMemorySyncLibraryContinueCard==='function'){
    var orig=storyMemorySyncLibraryContinueCard;
    window.storyMemorySyncLibraryContinueCard=function(){
      var r=orig.apply(this,arguments);
      labelCta();
      return r;
    };
    storyMemorySyncLibraryContinueCard=window.storyMemorySyncLibraryContinueCard;
  }
  labelCta();

})();
