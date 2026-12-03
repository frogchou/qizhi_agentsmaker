const test=require('node:test');
const assert=require('node:assert/strict');
const {mkdtemp,rm}=require('node:fs/promises');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const {seal,compile,readSnapshot,executableSnapshot}=require('../packages/assembled-agent/src/package.ts');
const {CodexCliRunner}=require('../packages/codex-runtime/src/index.ts');
const {mergeWorkspace,authoringWorkspace}=require('../workspace.ts');

test('the standalone compiler seals a candidate for the runtime installed on the target',async()=>{
  const previous=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  const dir=await mkdtemp(join(tmpdir(),'studio-seal-'));
  try {
    const config={agentId:'text-check',version:'1.2.0',displayName:'文本核对',capability:'text.check',
      workflow:'检查文字',description:'文本核对',criteria:['返回结果'],skills:[],mcpTools:[],datasetIds:[],capabilities:[]};
    const source='export function run(job){return {kind:"finish",output:{answer:job.input.brief}}}';
    config.useRuntimeNative=true;
    const generated={source,nativeInstructions:'阅读用户资料后核对事实。',inputFields:[],resultFields:[{name:'answer',type:'string',description:'结果'}],cases:[]};
    const dest=join(dir,'candidate');
    const sealed=await seal(dest,config,{skills:[],mcpTools:[]},generated,compile(source));
    const snapshot=await executableSnapshot(dest,sealed.packageDigest);
    assert.deepEqual(snapshot.config,config);
    const previousBase={digest:sealed.packageDigest,path:dest};
    const {workspace}=await authoringWorkspace(config.agentId,[{path:'spec.md',content:'来自当前草稿'}],previousBase);
    assert.equal(workspace.baseCandidateId,sealed.packageDigest);
    assert.equal(workspace.files.find(f=>f.path==='agent/src/business.ts').content,source);
    assert.equal(workspace.files.find(f=>f.path==='agent/native-instructions.md').content,generated.nativeInstructions);
    assert.equal(workspace.files.find(f=>f.path==='inputs/spec.md').content,'来自当前草稿');
    assert.equal(workspace.files.some(f=>f.path.includes('resources.lock')||f.path.includes('dist/business')),false);
    await assert.rejects(authoringWorkspace('other-agent',[],previousBase),/不属于/);
    assert.match((await readSnapshot(dest,sealed.packageDigest)).get('agent.yaml').toString(),/\/qizhi\/runtime\/packages\/assembled-agent\/src\/main.ts/);
    assert.equal(typeof CodexCliRunner,'function');
    const inspect=(index,page)=>JSON.parse(require('node:child_process').execFileSync(process.execPath,
      ['--import','tsx','engine.ts'],{input:JSON.stringify({action:'inspectPackage',path:dest,digest:sealed.packageDigest,index,page})}));
    const listing=inspect(null,0);
    const entry=listing.files.find(f=>f.path==='src/business.ts');
    assert.equal(inspect(entry.index,0).content,source);
    assert.equal(listing.files.some(f=>f.path==='seal.json'),true);
    assert.equal(inspect(entry.index,100).missing,true);
  } finally {
    if(previous===undefined)delete process.env.MG_ASSEMBLY_IMAGE;
    else process.env.MG_ASSEMBLY_IMAGE=previous;
    await rm(dir,{recursive:true,force:true});
  }
});


test('an unverified platform objection preserves the brief without asking the user to select a tool',async()=>{
  const {proposeConfig}=require('../packages/assembled-agent/src/generator.ts');
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-clarification-'));
  const request='创建一个智能体，名称叫月报助手。主要负责整理月报。';
  let calls=0;
  const runner={run:async()=>{
    calls++;
    return {lastMessage:JSON.stringify({kind:'answer',config:null,question:null,
      reply:'平台无法生成这个智能体。',platformBlockerQuote:null,inputBindings:[]})};
  }};
  try {
    const result=await proposeConfig({description:request,messages:[{role:'user',content:request}],workspacePath,runner});
    assert.equal(calls,2);
    assert.equal(result.kind,'draft_issue');
    assert.deepEqual(result.basics,{displayName:'月报助手',description:'整理月报'});
    assert.match(result.reply,/装配校验/);
    assert.equal(result.question,undefined);
    assert.equal(result.blocker,undefined);
    const resumed=await proposeConfig({description:request,messages:[{role:'user',content:request},
      {role:'assistant',content:'本轮未生成草稿。'},{role:'user',content:'继续整理'}],workspacePath,runner});
    assert.equal(resumed.kind,'draft_issue');
    assert.deepEqual(resumed.basics,result.basics);
    const consultation=await proposeConfig({description:'请解释上次的结果。',workspacePath,runner});
    assert.equal(consultation.kind,'answer');
  } finally {
    await rm(workspacePath,{recursive:true,force:true});
  }
});

test('a tool question is repaired within the turn and a genuine business question is shown',async()=>{
  const {proposeConfig}=require('../packages/assembled-agent/src/generator.ts');
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-business-question-'));
  const config={agentId:'price-check',displayName:'报价核对',version:'1.0.0',capability:'quote.compare',
    description:'比较报价',workflow:'按商品列出差额',criteria:[],skills:[],mcpTools:[],datasetIds:[],capabilities:[]};
  const responses=[{kind:'clarification',questionTopic:'implementation',question:'采用 A 还是 B？'},
    {kind:'draft',config,knowledgeUse:'none',inputBindings:[]},
    {kind:'clarification',questionTopic:'delivery',question:'按含税价还是未税价比较？'}];
  const runner={run:async()=>({lastMessage:JSON.stringify(responses.shift())})};
  try{
    const input={description:'创建一个比较报价的智能体。',workspacePath,runner};
    assert.equal((await proposeConfig(input)).kind,'draft');
    assert.equal((await proposeConfig(input)).question,'按含税价还是未税价比较？');
    assert.equal(responses.length,0);
  }finally{await rm(workspacePath,{recursive:true,force:true});}
});

test('resuming a legacy draft sends the same instructions as a draft with no obsolete blocker',async()=>{
  const {proposeConfig}=require('../packages/assembled-agent/src/generator.ts');
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-resume-'));
  const prompts=[];
  const runner={run:async({prompt})=>{
    prompts.push(prompt);
    return {lastMessage:JSON.stringify({kind:'answer',config:null,question:null,reply:'当前职责是整理月报。',inputBindings:[]})};
  }};
  const request={workspacePath,runner,description:'整理月报',messages:[{role:'user',content:'当前职责是什么？'}]};
  try {
    await proposeConfig(request);
    await proposeConfig({...request,pendingRequirement:{requirement:'把文件直接保存到事务记忆目录',
      reason:'事务记忆保存的是归档记录，脚本不能直接在其中写文件。事务工作文件可供后续工单继续编辑普通项目文件，检测到的私钥和凭据文件不会同步。'}});
    assert.equal(prompts.length,2);
    assert.equal(prompts[1],prompts[0]);
    assert.doesNotMatch(prompts[0],/阻塞已因工作文件能力更新而失效/);
  } finally {
    await rm(workspacePath,{recursive:true,force:true});
  }
});

test('workspace merges UTF-8 text with the project file policy and rejects collisions',()=>{
  const {files,skipped}=mergeWorkspace([],[
    {path:'business/notes.md',content:'核对'}, {path:'.env',content:'local'},
    {path:'credentials.md',content:'password = secret-fixture-string'}, {path:'dependencies.zip',content:'binary'}]);
  assert.deepEqual(files.map(x=>[x.path,x.bytes]),[['business/notes.md',6]]);
  assert.equal(skipped.length,3);
  assert.equal(mergeWorkspace(files,[{path:'business/notes.md',content:'升级'}]).files[0].content,'升级');
  assert.throws(()=>mergeWorkspace(files,[{path:'Business/other.md',content:'a'}]),/重名/);
  assert.throws(()=>mergeWorkspace(files,[{path:'../other.md',content:'a'}]),/路径/);
  assert.throws(()=>mergeWorkspace([],Array.from({length:33},(_,i)=>({path:i+'.md',content:'a'}))),/32/);
});
