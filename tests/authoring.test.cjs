const test=require('node:test');
const assert=require('node:assert/strict');
const {mkdtemp,rm}=require('node:fs/promises');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const {seal,compile,readSnapshot,executableSnapshot}=require('../packages/assembled-agent/src/package.ts');
const {CodexCliRunner}=require('../packages/codex-runtime/src/index.ts');
const {mergeWorkspace,authoringWorkspace}=require('../workspace.ts');

test('uploaded config is sealed with original bytes but kept out of authoring and previews',async()=>{
  const {workspacePrompt}=require('../packages/assembled-agent/src/draft-workspace-context.ts');
  const config='{"quote_api_token":"secret-fixture-721","width":800}';
  const {files}=mergeWorkspace([],[
    {path:'poster/config.json',content:config},
    {path:'poster/scripts/render.py',content:'print("source 721")'},
    {path:'poster/SKILL.md',content:'使用两步流程'},
  ]);
  assert.equal(files.length,3);
  const {workspace,assets}=await authoringWorkspace('poster',files);
  for(const role of ['assistant','author']){
    const prompt=workspacePrompt(workspace,role);
    assert.doesNotMatch(prompt,/secret-fixture-721/);
    assert.match(prompt,/quote_api_token/);
    assert.match(prompt,/scripts\/config.json/);
    assert.match(prompt,/source 721/);
  }
  assert.equal(assets.find(file=>file.path==='scripts/config.json').content,config);
  const {checkAssemblyInputBindings}=require('../packages/assembled-agent/src/assembly-input-bindings.ts');
  const paths=assets.map(file=>file.path);
  const check=(source,owner,resource)=>checkAssemblyInputBindings([{input:'程序结果',owner,source,resource}],{useRuntimeNative:true},true,{},undefined,paths);
  assert.doesNotThrow(()=>check('package_script','runtime','scripts/render.py'));
  assert.throws(()=>check('package_script','runtime','scripts/unknown.py'));
  assert.throws(()=>check('authorized_resource','platform','scripts/render.py'));
  assert.throws(()=>check('package_script','runtime','scripts/config.json'));
  const {checkedScripts}=require('../packages/assembled-agent/src/script-files.ts');
  assert.throws(()=>checkedScripts([{path:'scripts/config.json',content:'{"token":"invented-413"}'}],[],assets),/凭据/);
});

test('native assembly checks the reply interface without inventing a development work order',async()=>{
  const {generateCandidate}=require('../packages/assembled-agent/src/generator.ts');
  const {runAssertions}=require('../packages/assembled-agent/src/examples.ts');
  const previous=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  const dir=await mkdtemp(join(tmpdir(),'studio-native-'));
  try {
    const config={agentId:'software-dev',version:'1.0.0',displayName:'开发助手',capability:'software.development',
      workflow:'按工单指定的相对路径交付文件，写入中台下发的事务记忆目录。',description:'开发软件',
      criteria:['保留工单要求的目录层级'],skills:[],mcpTools:[],datasetIds:[],capabilities:[],
      useRuntimeNative:true,acceptanceModel:'package_expectations'};
    const source='export function run(job){return {kind:"finish",output:{},delivery:{version:1,items:[{kind:"text",format:"text",body:job.native.text}]}}}';
    const requests=[];
    const runner={run:async({prompt})=>{
      requests.push(prompt);
      return {lastMessage:JSON.stringify({source,nativeInstructions:config.workflow,inputFields:[],resultFields:[],
        inputBindings:[{input:'随包检查程序',owner:'runtime',source:'package_script',resource:'scripts/task.py'}],
        cases:[{name:'按相对路径交付开发文件',required:true,inputJson:'{"brief":"开发软件"}',files:[],replies:[],
          expect:[{path:'/delivery/items/0/path',operator:'equals',valueJson:'"outputs/src/main.py"'}]}]})};
    }};
    const packagePath=join(dir,'candidate');
    const materials=[{path:'demo/config.json',content:'{"token":"fixture-9342"}'},{path:'demo/scripts/task.py',content:'print("demo")'},{path:'demo/.env',content:'API_KEY=fixture-589'}];
    const {workspace,assets}=await authoringWorkspace(config.agentId,materials);
    const sealed=await generateCandidate({config,packagePath,runner,toolResults:{version:1,encoding:"json-text",marker:"tool-result-test-marker"},workspacePath:dir,workspace,uploadedAssets:assets,resources:{skills:[],mcpTools:[]}});
    const check=await authoringWorkspace(config.agentId,[],{path:packagePath,digest:sealed.packageDigest});
    assert.doesNotMatch(JSON.stringify([check.workspace,check.sourceFiles]),/fixture-9342|fixture-589/);
    assert.equal(check.snapshot.get('scripts/config.json').toString(),materials[0].content);
    assert.equal(check.snapshot.get('scripts/task.py').toString(),materials[1].content);
    assert.equal(check.snapshot.get('scripts/agent-config-env.txt').toString(),materials[2].content);
    assert.equal(requests.length,1);
    assert.ok(requests[0].includes('tool-result-test-marker'));
    assert.ok(requests[0].includes('JSON.parse'));
    assert.ok(requests[0].includes('命令行参数传入密码'));
    const expectedDigest=sealed.packageDigest;
    const snapshot=await executableSnapshot(packagePath,expectedDigest);
    assert.deepEqual(snapshot.config.criteria,config.criteria);
    assert.equal(snapshot.cases.length,1);
    assert.doesNotMatch(JSON.stringify(snapshot.cases),/main\.py|目录层级/);
    const run=isolated=>runAssertions({packagePath,expectedDigest,workspacePath:dir,isolated});
    const report=await run(async({code,job})=>{
      const compiled=await import('data:text/javascript;base64,'+Buffer.from(code).toString('base64'));
      return compiled.run(job);
    });
    assert.equal(report.length,2);
    assert.ok(report.every(row=>row.category==='platform'&&row.passed),JSON.stringify(report));
    const broken=await run(async()=>({kind:'finish',output:{}}));
    assert.ok(broken.some(row=>row.required&&!row.passed));
  } finally {
    if(previous===undefined)delete process.env.MG_ASSEMBLY_IMAGE;
    else process.env.MG_ASSEMBLY_IMAGE=previous;
    await rm(dir,{recursive:true,force:true});
  }
});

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

test('assembly tasks are performed now and never converted into runtime workflow by a bad proposal',async()=>{
  const {proposeConfig}=require('../packages/assembled-agent/src/generator.ts');
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-separation-'));
  const config={agentId:'video-kit',displayName:'产品视频',version:'1.0.0',capability:'video.make',
    description:'制作产品宣传视频',workflow:'接收素材，使用随包工具制作并交付成片',criteria:[],skills:[],mcpTools:[],datasetIds:[],capabilities:[]};
  const draft={kind:'draft',config,knowledgeUse:'none',inputBindings:[]};
  const wrong={...draft,config:{...config,workflow:'一、智能体包装配\n从用户指定的 https://github.com/example/kit 自主下载 Skill，将其内置到智能体包中。\n二、制作成片。'}};
  const attempt=async (description,replies,extra={})=>proposeConfig({description,workspacePath,...extra,
    runner:{run:async()=>({lastMessage:JSON.stringify(replies.shift())})}});
  try{
    const task='你从我给你的地址自己下载吧，如果运行这个skill的条件不具备，在执行skill前要补齐软件依赖上的不足。';
    const receipt={source:'github',count:3,entries:['kit/SKILL.md'],dependencies:['requirements.txt']};
    const fixed=await attempt(task,[wrong,draft],{assemblyAction:receipt});
    assert.equal(fixed.config.workflow,config.workflow);
    assert.equal((await attempt(task,[wrong,wrong],{assemblyAction:receipt})).kind,'answer');
    const inspect='请帮我检查上传的脚本缺少哪些依赖，列出来给我。';
    assert.equal((await attempt(inspect,[draft,{kind:'answer',reply:'需要 ffmpeg。',config:null,question:null}])).reply,'需要 ffmpeg。');
    assert.equal((await attempt('把上传的文件分析一下，列出依赖。',[draft,draft])).kind,'answer');
    assert.equal((await attempt(task,[{...draft,reply:'已安装所有依赖并发布智能体包。'},draft],{assemblyAction:receipt})).reply,undefined);
    const runtime='新建一个智能体，每次接到工单后由智能体从 GitHub 下载 Skill 并检查文件。';
    const down={...draft,config:{...config,workflow:'从 GitHub 下载 Skill 并检查文件。'}};
    assert.equal((await attempt(runtime,[down])).kind,'draft');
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
  const request={workspacePath,runner,options:{platformContract:{transactions:{toolResults:{version:1,encoding:'json-text',marker:'dialogue-marker'}}}},description:'整理月报',messages:[{role:'user',content:'当前职责是什么？'}]};
  try {
    await proposeConfig(request);
    await proposeConfig({...request,pendingRequirement:{requirement:'把文件直接保存到事务记忆目录',
      reason:'事务记忆保存的是归档记录，脚本不能直接在其中写文件。事务工作文件可供后续工单继续编辑普通项目文件，检测到的私钥和凭据文件不会同步。'}});
    assert.equal(prompts.length,2);
    assert.equal(prompts[1],prompts[0]);
    assert.ok(prompts[0].includes('命令行参数传入密码'));
    assert.ok(prompts[0].includes('dialogue-marker')&&prompts[0].includes('JSON.parse'));
    assert.doesNotMatch(prompts[0],/阻塞已因工作文件能力更新而失效/);
  } finally {
    await rm(workspacePath,{recursive:true,force:true});
  }
});

test('workspace merges UTF-8 text with the project file policy and rejects collisions',()=>{
  const {files,skipped}=mergeWorkspace([],[
    {path:'business/notes.md',content:'核对'}, {path:'.env',content:'local'},
    {path:'credentials.md',content:'password = secret-fixture-string'}, {path:'dependencies.zip',content:'binary'}]);
  assert.deepEqual(files.map(x=>[x.path,x.bytes]),[['.env',5],['business/notes.md',6],['credentials.md',32]]);
  assert.equal(skipped.length,1);
  assert.equal(mergeWorkspace(files,[{path:'business/notes.md',content:'升级'}]).files[1].content,'升级');
  assert.throws(()=>mergeWorkspace(files,[{path:'Business/other.md',content:'a'}]),/重名/);
  assert.throws(()=>mergeWorkspace(files,[{path:'../other.md',content:'a'}]),/路径/);
  const many=mergeWorkspace([],Array.from({length:1024},(_,i)=>({path:i+'.md',content:i?'a':'长文本'.repeat(50000)})));
  assert.equal(many.files.length,1024);
  assert.equal(many.files[0].bytes,450000);
});

test('uploaded Skill and its references guide the draft and generated handoff without granting tools',async()=>{
  const {workspacePrompt}=require('../packages/assembled-agent/src/draft-workspace-context.ts');
  const {workspace}=await authoringWorkspace('reporter',[
    {path:'reports/SKILL.md',content:'按地区汇总，参照 references/format.md'},
    {path:'reports/references/format.md',content:'按金额降序列出地区'},
  ]);
  for(const role of ['assistant','author']){
    const prompt=workspacePrompt(workspace,role);
    assert.match(prompt,/按地区汇总/);
    assert.match(prompt,/按金额降序列出地区/);
    assert.match(prompt,/SKILL\.md/);
    assert.match(prompt,/独立执行/);
    assert.match(prompt,/分支条件/);
    assert.match(prompt,/装配路径/);
    assert.match(prompt,/删除.*资料/);
    assert.doesNotMatch(prompt,/按所列稳定相对路径引用来源|按文件名说明处理顺序/);
    if(role==='assistant') assert.match(prompt,/仅在 reply.*config\.workflow/);
    else assert.match(prompt,/nativeInstructions.*旧草稿/);
    assert.match(prompt,/不自动授权/);
  }
  assert.doesNotMatch(workspacePrompt(workspace,'review'),/仅在 reply|删除.*资料/);
  const general=await authoringWorkspace('maintenance',[
    {path:'procedures/guide.txt',content:'先核对设备序号。'},
    {path:'procedures/rules.csv',content:'逾期,转人工复查'},
    {path:'procedures/tools/check.py',content:'print("ok")'},
  ]);
  for (const role of ['assistant','author']) {
    const prompt=workspacePrompt(general.workspace,role);
    assert.match(prompt,/先核对设备序号/);
    assert.match(prompt,/逾期,转人工复查/);
    assert.match(prompt,/独立执行/);
    assert.match(prompt,/实际随包/);
    assert.match(prompt,/"packagePath":"scripts\/check.py"/);
  }
});

test('the standalone seal binds original binary Skill paths, sizes and hashes',async()=>{
  const {writeFile}=require('node:fs/promises');
  const {createHash}=require('node:crypto');
  const previous=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  const dir=await mkdtemp(join(tmpdir(),'asset-tree-'));
  try {
    const path='skill-assets/海报/模板/sample.bin',bytes=Buffer.from([0,255,17,133]);
    const config={agentId:'binary-check',version:'1.0.0',displayName:'资料核对',capability:'binary.check',
      workflow:'核对资料',description:'核对资料',criteria:['返回结果'],skills:[],mcpTools:[],datasetIds:[],capabilities:[]};
    const source='export function run(job){return {kind:"finish",output:{}}}', candidate=join(dir,'candidate');
    const sealWith=assets=>seal(candidate,config,{skills:[],mcpTools:[]},{source,cases:[],inputFields:[],resultFields:[]},compile(source),
      undefined,[],undefined,undefined,undefined,undefined,[],assets);
    await assert.rejects(sealWith(new Map([['skill-assets/../../escape',bytes]])));
    const {packageDigest}=await sealWith(new Map([[path,bytes]]));
    const snapshot=await readSnapshot(candidate,packageDigest,true);
    assert.deepEqual(snapshot.get(path),bytes);
    assert.deepEqual(JSON.parse(snapshot.get('build.json')).skillAssets,[{path,sizeBytes:bytes.length,sha256:createHash('sha256').update(bytes).digest('hex')}]);
    assert.deepEqual((await executableSnapshot(candidate,packageDigest)).skillAssets.get(path),bytes);
    await writeFile(join(candidate,path),Buffer.alloc(bytes.length));
    await assert.rejects(readSnapshot(candidate,packageDigest),/摘要/);
  } finally {
    if(previous===undefined)delete process.env.MG_ASSEMBLY_IMAGE; else process.env.MG_ASSEMBLY_IMAGE=previous;
    await rm(dir,{recursive:true,force:true});
  }
});
