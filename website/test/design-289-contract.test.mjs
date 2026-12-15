import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {resolve,dirname} from 'node:path';
const root=resolve(dirname(fileURLToPath(import.meta.url)),'../..');
const file=p=>readFileSync(resolve(root,p),'utf8');
const html=file('website/index.html'),css=file('website/assets/style.css'),js=file('website/assets/main.js');
const color=s=>{const h=s.replace('#','');return [0,2,4].map(i=>parseInt(h.slice(i,i+2),16)/255).map(c=>c<=.04045?c/12.92:((c+.055)/1.055)**2.4)};
function contrast(a,b){const L=x=>{const c=color(x);return c[0]*.2126+c[1]*.7152+c[2]*.0722};const v=L(a),w=L(b);return (Math.max(v,w)+.05)/(Math.min(v,w)+.05)}
test('desktop Korean menu labels are readable on the header',()=>{
 const rule=css.match(/\.primary-nav \.nav-ko\s*\{([^}]+)\}/)?.[1]||'';
 const font=Number(rule.match(/font-size:\s*([\d.]+)px/)?.[1]);
 const fg=rule.match(/color:\s*(#[\da-fA-F]{6})/)?.[1];
 const bg=css.match(/--cgi-black:\s*(#[\da-fA-F]{6})/)?.[1];
 assert.ok(font>=11,'font '+font+'px is smaller than 11px');
 assert.ok(fg&&bg,'explicit contrast colors required');
 assert.ok(contrast(fg,bg)>=4.5,'contrast below 4.5:1');
});
test('footer phone, business number and address chunks are unbreakable',()=>{
 assert.match(css,/\.foot-nowrap\s*\{[^}]*white-space:\s*nowrap/);
 const groups=['사업자등록번호 410-86-46283','[57248] 전라남도 장성군','남면 나노산단로 102','TEL 062) 576-8100','061) 801-8100','FAX 062) 576-8181'];
 for(const chunk of groups)assert.ok(html.includes('<span class="foot-nowrap">'+chunk+'</span>'),'missing nowrap '+chunk);
 assert.match(html,/<span class="foot-nowrap"><a href="tel:0625768100">062\) 576-8100<\/a><\/span>/);
});
test('mobile navigation has full-height opaque backing and locks html and body',()=>{
 const mobile=css.slice(css.indexOf('@media (max-width: 900px)'),css.indexOf('@media (max-width: 620px)'));
 assert.match(mobile,/\.primary-nav\s*\{[^}]*position:\s*fixed/);
 assert.match(mobile,/\.primary-nav\s*\{[^}]*inset:\s*64px 0 0/);
 assert.match(mobile,/\.primary-nav\s*\{[^}]*background:\s*var\(--cgi-black\)/);
 assert.match(mobile,/html\.nav-open,\s*body\.nav-open\s*\{\s*overflow:\s*hidden/);
 assert.match(js,/document\.documentElement\.classList\.toggle\('nav-open', open\)/);
 assert.match(js,/document\.documentElement\.classList\.remove\('nav-open'\)/);
});

test('the open mobile menu keeps the logo and close control fixed above the overlay', () => {
 const mobile = css.slice(css.indexOf('@media (max-width: 900px)'),css.indexOf('@media (max-width: 620px)'));
 assert.match(mobile,/html\.nav-open \.site-head\s*\{[^}]*position:\s*fixed/);
 assert.match(mobile,/html\.nav-open \.site-head\s*\{[^}]*top:\s*0/);
});
