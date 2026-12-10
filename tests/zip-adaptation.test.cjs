const test = require('node:test');
const assert = require('node:assert/strict');
const {mkdtemp, writeFile, rm} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {join} = require('node:path');
const {createHash}=require('node:crypto');
const {authoringWorkspace,mergeWorkspace}=require('../workspace.ts');
const {workspacePrompt}=require('../packages/assembled-agent/src/draft-workspace-context.ts');
const {applySkillEdits}=require('../packages/assembled-agent/src/skill-adaptation.ts');
const digest=b=>createHash('sha256').update(b).digest('hex');
test('ZIP sources, offline binaries and identically named auxiliary scripts retain layout, size and checksums',async()=>{
 const root=await mkdtemp(join(tmpdir(),'studio-zip-'));
 try {
  const entries=[];
  for (const [path,value] of Object.entries({'kit/SKILL.md':'1. sample\n2. check','kit/scripts/run.py':'print(1)','kit/extra/run.py':'print(2)','kit/vendor/data.whl':Buffer.from([255,0,27])})){
   const bytes=Buffer.from(value),sha256=digest(bytes),assetFile=join(root,sha256);
   await writeFile(assetFile,bytes);
   entries.push({path,content:typeof value==='string'?value:'',binary:typeof value!=='string',bytes:bytes.length,sha256,assetFile});
  }
  const merged=mergeWorkspace(entries,[{path:'readme.md',content:'note'}]);
  assert.equal(merged.files.find(f=>f.binary).sha256,entries[3].sha256);
  assert.throws(()=>mergeWorkspace(entries,[{path:'KIT/extra/run.py',content:'x'}]));
  const {skillAssets,workspace}=await authoringWorkspace('sample',entries);
  assert.deepEqual(skillAssets.get('skill-assets/kit/vendor/data.whl'),Buffer.from([255,0,27]));
  assert.equal(skillAssets.size,4);
  const prompt=workspacePrompt(workspace,'author');
  assert.match(prompt,/skill-assets\/kit\/extra\/run.py/);
  assert.match(prompt,/"status":"binary"/);
  assert.ok(!prompt.includes(root));
  await writeFile(entries[0].assetFile,'tamper');
  await assert.rejects(authoringWorkspace('sample',entries),/摘要|内容|校验/);
 }finally{await rm(root,{recursive:true,force:true});}
});
test('bounded exact edits adapt plain text without altering the uploaded asset or replacing binaries',()=>{
 const p='skill-assets/x/render.py',bin='skill-assets/x/font.ttf',src=Buffer.from('import pathlib\nOUTPUT="/tmp/out"\nrender(OUTPUT)\n');
 const assets=new Map([[p,src],[bin,Buffer.from([255,0])]]);
 const edit={path:p,before:'"/tmp/out"',after:'sys.argv[1]'};
 const file={path:'inputs/x/render.py',packagePath:p,content:src.toString()};
 const workspace={files:[file]};
 assert.match(applySkillEdits(assets,[edit],workspace).get(p).toString(),/sys.argv/);
 assert.match(assets.get(p).toString(),/tmp\/out/);
 for(const e of [{...edit,path:bin},{...edit,path:'../outside'},{...edit,before:'missing'},{...edit,before:src.toString()}])
   assert.throws(()=>applySkillEdits(assets,[e],workspace));
});

test('read-only authoring tool can page text outside inline context and refuses unlisted paths',async()=>{
 const {execFileSync}=require('node:child_process'),{mkdir}=require('node:fs/promises');
 const dir=await mkdtemp(join(tmpdir(),'zip-read-'));
 try{
  const path='skill-assets/notes.md';
  await mkdir(join(dir,'skill-assets'));
  await writeFile(join(dir,path),'a'.repeat(16000)+'test tail');
  await writeFile(join(dir,'skill-inventory.json'),JSON.stringify([{path,binary:false}]));
  const call=(id,name,args)=>JSON.stringify({jsonrpc:'2.0',id,method:'tools/call',params:{name,arguments:args}});
  const wire=[call(1,'list_files',{}),call(2,'read_text',{path,offset:16000}),call(3,'read_text',{path:'../notes.md'})].join('\n')+'\n';
  const lines=execFileSync(process.execPath,[require.resolve('../packages/codex-runtime/src/skill-reader.cjs'),dir],{input:wire,encoding:'utf8'}).trim().split('\n').map(JSON.parse);
  assert.equal(JSON.parse(lines[0].result.content[0].text).files[0].path,path);
  assert.equal(JSON.parse(lines[1].result.content[0].text).text,'test tail');
  assert.equal(lines[2].result.isError,true);
 }finally{await rm(dir,{recursive:true,force:true});}
});
test('generation applies requested source adaptation and seals every original binary in the candidate',async()=>{
 const {generateCandidate}=require('../packages/assembled-agent/src/generator.ts');
 const {readSnapshot}=require('../packages/assembled-agent/src/package.ts');
 const {readFile}=require('node:fs/promises');
 const dir=await mkdtemp(join(tmpdir(),'zip-gen-'));
 const old=process.env.MG_ASSEMBLY_IMAGE;process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
 try{
 const code='from pathlib import Path\nprint(Path("old"))\n', entries=[];
 for(const [path,bytes,binary] of [['kit/scripts/tool.py',Buffer.from(code),false],['kit/fonts/demo.ttf',Buffer.from([0,128,254]),true]]){
   const sha256=digest(bytes),assetFile=join(dir,sha256);await writeFile(assetFile,bytes);
   entries.push({path,bytes:bytes.length,assetFile,sha256,binary,content:binary?'':code});
 }
 const {workspace,skillAssets}=await authoringWorkspace('toolkit',entries),path='skill-assets/kit/scripts/tool.py';
 const config={agentId:'toolkit',version:'1.0.0',displayName:'样包',capability:'tools.render',description:'制作工单要求的作品',
  workflow:'按工单提供的要求预览再生成作品。',criteria:['预览和成品均可读取'],skills:[],mcpTools:[],datasetIds:[],capabilities:[],useRuntimeNative:true,acceptanceModel:'package_expectations'};
 const dest=join(dir,'candidate');
 const {packageDigest}=await generateCandidate({config,workspace,skillAssets,workspacePath:dir,packagePath:dest,resources:{skills:[],mcpTools:[]},runner:{async run(req){
   assert.equal(await readFile(join(req.workspacePath,path),'utf8'),code);
   assert.equal(req.skillReader,true);
   return {lastMessage:JSON.stringify({source:'export function run(job){return {kind:"finish",output:{},delivery:{version:1,items:[{kind:"text",format:"text",body:job.native.text}]}}}',nativeInstructions:config.workflow,
    skillEdits:[{path,before:'"old"',after:'"new"'}],scripts:[],cases:[],inputFields:[],resultFields:[],inputBindings:[]})};
 }}});
 const snapshot=await readSnapshot(dest,packageDigest);
 assert.equal(snapshot.get(path).toString(),code.replace('"old"','"new"'));
 assert.deepEqual(snapshot.get('skill-assets/kit/fonts/demo.ttf'),Buffer.from([0,128,254]));
 assert.equal(skillAssets.get(path).toString(),code);
 }finally{if(old===undefined)delete process.env.MG_ASSEMBLY_IMAGE;else process.env.MG_ASSEMBLY_IMAGE=old;await rm(dir,{recursive:true,force:true});}
});
