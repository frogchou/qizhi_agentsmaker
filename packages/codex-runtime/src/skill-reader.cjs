// Private, per-turn MCP server. Only reads approved, redacted text copies.
'use strict';
const {readFileSync}=require('node:fs');
const {resolve,join}=require('node:path');
const {createInterface}=require('node:readline');
const root=resolve(process.argv[2]);
const entries=JSON.parse(readFileSync(join(root,'skill-inventory.json'),'utf8'));
const list={name:'list_files',description:'列出本轮 Skill 包的文件，含二进制资源的元数据。',inputSchema:{type:'object',properties:{offset:{type:'integer',minimum:0}},additionalProperties:false}};
const read={name:'read_text',description:'按路径分页读取已导入的 Skill 文本，offset 为字符位置。',inputSchema:{type:'object',properties:{path:{type:'string'},offset:{type:'integer',minimum:0}},required:['path'],additionalProperties:false}};
function handle(m){
 if(m.method==='initialize')return {protocolVersion:['2025-11-25','2025-06-18','2025-03-26','2024-11-05'].includes(m.params?.protocolVersion)?m.params.protocolVersion:'2025-06-18',capabilities:{tools:{}},serverInfo:{name:'qizhi-skill-reader',version:'1.0.0'}};
 if(m.method==='ping')return {};
 if(m.method==='tools/list')return {tools:[list,read]};
 if(m.method!=='tools/call')throw Error('method');
 const {name,arguments:a={}}=m.params||{};
 const offset=a.offset??0;
 if(!Number.isSafeInteger(offset)||offset<0)throw Error('offset');
 let value;
 if(name===list.name){
  value={files:entries.slice(offset,offset+50),nextOffset:offset+50<entries.length?offset+50:null};
 }else if(name===read.name){
  const e=entries.find(e=>e.path===a.path);
  if(!e||e.binary||!e.path.startsWith('skill-assets/')||e.path.includes('\\')||e.path.includes(':')||e.path.split('/').some(s=>!s||s==='..'||s==='.'))
    return {isError:true,content:[{type:'text',text:'该路径没有可供阅读的文本。'}]};
  const text=readFileSync(join(root,e.path),'utf8');
  value={path:e.path,text:text.slice(offset,offset+16000),nextOffset:offset+16000<text.length?offset+16000:null};
 }else throw Error('tool');
 return {content:[{type:'text',text:JSON.stringify(value)}]};
}
createInterface({input:process.stdin}).on('line',line=>{
 let m;
 try{m=JSON.parse(line);if(m.id==null)return;process.stdout.write(JSON.stringify({jsonrpc:'2.0',id:m.id,result:handle(m)})+'\n');}
 catch{if(m?.id!=null)process.stdout.write(JSON.stringify({jsonrpc:'2.0',id:m.id,error:{code:-32602,message:'无效的只读资料请求'}})+'\n');}
});
