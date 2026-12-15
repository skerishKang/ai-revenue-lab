import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {fileURLToPath} from 'node:url';
import {resolve,dirname} from 'node:path';
const base=resolve(dirname(fileURLToPath(import.meta.url)),'..');
const html=readFileSync(resolve(base,'index.html'),'utf8');
const main=readFileSync(resolve(base,'assets/main.js'),'utf8');
const company=readFileSync(resolve(base,'assets/company.js'),'utf8');
const css=readFileSync(resolve(base,'assets/style.css'),'utf8');
const consult=html.slice(html.indexOf('<div class="panel consult"'),html.indexOf('<div class="grid-2 support-grid">'));
const contact=html.slice(html.indexOf('<div class="grid-2 support-grid">'),html.indexOf('</section>',html.indexOf('<div class="grid-2 support-grid">')));
test('#293 excludes NNNN only at homepage brand rendering, keeps counted list accurate',()=>{
 assert.match(main,/function renderBrands\(list\)\s*\{[\s\S]{0,400}NNNN/);
 assert.match(main,/String\(name\s*\|\|\s*''\)\.trim\(\)\.toUpperCase\(\)/);
 assert.match(main,/brandNote/);
 assert.match(main,/취급 브랜드 '\s*\+\s*list\.length\s*\+\s*'종'/);
});
test('#296 duplicate contact lines removed from consulting panel but preserved in CONTACT panel',()=>{
 assert.doesNotMatch(consult,/data-cgi-consult|consult-contact/);
 assert.doesNotMatch(consult,/<li><span class="k">(전화|이메일|상담 시간)<\/span>/);
 for(const item of ['전화 상담 062) 576-8100','이메일로 상담 요청','장비 구매','상담 때 알려 주시면 좋은 정보'])assert.ok(consult.includes(item),item);
 for(const item of ['상담 시간','이메일','062) 576-8100','061) 801-8100'])assert.ok(contact.includes(item),item);
 assert.match(css,/\.consult-grid\s*\{\s*display:\s*grid;\s*grid-template-columns:\s*minmax\(0,\s*1fr\)/);
});
test('website visible phone numbers are standardized, no dial or mailto modification',()=>{
 assert.doesNotMatch(html,/062-576-8100|061-801-8100/);
 assert.ok(html.includes('062) 576-8100')&&html.includes('061) 801-8100'));
 // Shared company data serves the shop too; only homepage-visible labels are standardized.
 assert.match(html,/href="tel:0625768100"/);
 assert.match(html,/href="tel:0618018100"/);
});
test('representative-approved overview logo and tagline are left intact; years green and item dots gray',()=>{
 assert.match(company,/taglineEn:\s*"We express the Creation of God through Industry"/);
 assert.ok(css.includes('.timeline > li::before') && css.includes('background: var(--cgi-green);'));
 assert.match(css,/\.timeline-full \.tl-items li::before\s*\{[^}]*background:\s*#9ca3a0/);
});
