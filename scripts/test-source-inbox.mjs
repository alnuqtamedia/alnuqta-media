import fs from 'node:fs';import vm from 'node:vm';import assert from 'node:assert/strict';
const html=fs.readFileSync('admin/dashboard.html','utf8');
const rows=Array.from({length:6},(_,i)=>({id:'tip-'+i,subject:'private <title>',details:'Private <script>alert(1)</script>',status:'new',created_at:'2026-12-05',retention_until:'2027-01-05',attachment_path:'private/file.pdf',attachment_name:'file.pdf',attachment_size:12}));
const nodes=new Map();const node=()=>({textContent:'',innerHTML:'',children:[],appendChild(x){this.children.push(x)}});const $=id=>{if(!nodes.has(id))nodes.set(id,node());return nodes.get(id)};
let signedResult={data:{signedUrl:'https://example.supabase.co/storage/v1/object/sign/source-submissions/private/file.pdf?token=test'}},requests=[];
const query={select(){return this},order(){return this},limit:async()=>({data:rows,error:null})};
const ctx=vm.createContext({URL,Date,Math,Number,String,Error,currentProfile:{role:'owner'},currentUser:{id:'owner'},SUPABASE_URL:'https://example.supabase.co',$,document:{querySelectorAll:()=>[],createElement:tag=>({tag})},client:{from:name=>{assert.equal(name,'source_submissions');return query},storage:{from:bucket=>{assert.equal(bucket,'source-submissions');return{createSignedUrl:async(...args)=>{requests.push(args);return signedResult}}}}}});
vm.runInContext(html.slice(html.indexOf('function esc('),html.indexOf('const coverCreditValues')),ctx);
vm.runInContext(html.slice(html.indexOf('async function loadSubmissions('),html.indexOf('async function updateSubmissionStatus(')),ctx);
for(const role of ['owner','editor']){ctx.currentProfile.role=role;await ctx.loadSubmissions();assert.match($('inboxStatus').textContent,/6/);assert.equal(($('submissions').innerHTML.match(/<article /g)||[]).length,6);assert(!$('submissions').innerHTML.includes('data-action="delete"'));assert(!$('submissions').innerHTML.includes('<script>'));assert($('submissions').innerHTML.includes('&lt;script&gt;'));}
ctx.currentProfile.role='writer';$('submissions').innerHTML='unchanged';await ctx.loadSubmissions();assert.equal($('submissions').innerHTML,'unchanged');
ctx.currentProfile.role='owner';await ctx.downloadSubmission(rows[0]);assert.deepEqual(JSON.parse(JSON.stringify(requests[0])),['private/file.pdf',300,{download:'file.pdf'}]);const link=$('inboxStatus').children[0];assert.equal(link.target,'_blank');assert.equal(link.rel,'noopener noreferrer');assert.match(link.href,/source-submissions/);
signedResult={error:{message:'permission denied'}};await ctx.downloadSubmission(rows[0]);assert.match($('inboxStatus').textContent,/permission denied/);
signedResult={data:{signedUrl:'https://attacker.test/document'}};await ctx.downloadSubmission(rows[0]);assert.match($('inboxStatus').textContent,/غير صالح/);
signedResult={data:{}};await ctx.downloadSubmission(rows[0]);assert.match($('inboxStatus').textContent,/لم يصل/);
console.log('PASS private inbox: six owner/editor messages render, text escaped, writer blocked, no article-delete controls, five-minute private download and explicit error handling.');
