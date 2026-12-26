// 새 빌드 폴더에만 쓴다. 원본과 이전 배포 파일은 건드리지 않는다.
const fs=require('node:fs');
const path=require('node:path');
const {execFileSync}=require('node:child_process');
const {createHash}=require('node:crypto');

function renderShell(html,read,emit){
  const hints=new Set();
  const resource=/<(?:script|link)\b[^>]*?\b(?:href|src)="((?:\.\/)?[\w./-]+\.(?:css|m?js))"[^>]*>/gi;
  const result=html.replace(resource,(tag,url)=>{
    const source=read(url);
    if(url.endsWith('.css')){
      // 같은 위치에 넣어 우선순위와 id를 유지한다. 상대 경로나 외부 의존성은 자동 변환하지 않는다.
      if(!/\brel="stylesheet"/.test(tag)||/\bmedia=/.test(tag)||/url\s*\(|@import|<\/style/i.test(source))return tag;
      const id=tag.match(/\bid="[\w-]+"/)?.[0];
      return `<style${id?' '+id:''}>${source}</style>`;
    }
    const stamp=createHash('sha256').update(source).digest('hex');
    const href=url.replace(/\.(m?js)$/,`.${stamp}.$1`);
    emit(href,source);
    if(/^<script\b/.test(tag))hints.add(href);
    if(/\brel="preload"/.test(tag))return '';
    return tag.replace(`"${url}"`,`"${href}"`);
  });
  const preload=Array.from(hints,url=>`<link rel="preload" as="script" href="${url}">`).join('\n');
  return result.replace('</title>','</title>\n'+preload);
}

function build(source,destination,revision){
  const root=path.resolve(source);
  const out=path.resolve(destination);
  const sub=path.relative(root,out);
  if(!sub||(!sub.startsWith('..')&&!path.isAbsolute(sub))||fs.existsSync(out))throw Error('새 출력 폴더가 필요합니다.');
  if(!/^[0-9a-f]{40}$/i.test(revision))throw Error('커밋 번호를 확인하세요.');
  const read=url=>{
    const file=path.resolve(root,url);
    if(path.relative(root,file).startsWith('..'))throw Error('잘못된 파일 참조');
    return fs.readFileSync(file,'utf8');
  };
  const published=new Map();
  const html=renderShell(read('index.html'),read,(file,text)=>published.set(file,text));
  const version=JSON.parse(read('version.json'));
  version.build=revision;
  fs.cpSync(root,out,{recursive:true});
  for(const [file,text] of published)fs.writeFileSync(path.join(out,file),text);
  fs.writeFileSync(path.join(out,'index.html'),html);
  fs.writeFileSync(path.join(out,'version.json'),JSON.stringify(version,null,2)+'\n');
}
if(require.main===module){
  const revision=process.env.CF_PAGES_COMMIT_SHA||execFileSync('git',['rev-parse','HEAD'],{cwd:__dirname,encoding:'utf8'}).trim();
  build(path.join(__dirname,'../public'),process.argv[2]||path.join(__dirname,'../dist'),revision);
}
module.exports={build,renderShell};
