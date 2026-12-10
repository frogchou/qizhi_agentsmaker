const test=require('node:test');
const assert=require('node:assert/strict');
const {mkdtemp,rm}=require('node:fs/promises');
const {tmpdir}=require('node:os');
const {join}=require('node:path');
const {checkedResources,compile,executableSnapshot,readSnapshot,seal}=require('../packages/assembled-agent/src/package.ts');
const {proposeConfig}=require('../packages/assembled-agent/src/generator.ts');
const {runAssertions}=require('../packages/assembled-agent/src/examples.ts');
const {publicCapabilityCatalog,capabilityParameters}=require('../packages/assembled-agent/src/capability-contracts.ts');
const {skillBundleDigest}=require('../packages/codex-runtime/src/assembly-resources-skill.ts');

const pin={id:'guide',version:'1.0.0',digest:'a'.repeat(64)};
const lookup={id:'lookup',version:'1.0.0',digest:'b'.repeat(64)};
const config={agentId:'text-check',version:'1.0.0',displayName:'文本检查',capability:'text.check',description:'核对文字',workflow:'整理报告',
  criteria:[],skills:['guide@1.0.0'],mcpTools:['lookup@1.0.0'],datasetIds:[],capabilities:[]};
const refs={format:'platform-resource-refs/v1',skills:[pin],mcpTools:[lookup]};
const options={skills:[{id:'guide@1.0.0',digest:pin.digest,description:'公开目录说明'}],mcpTools:[{id:'lookup@1.0.0',digest:lookup.digest,description:'核对文本',effect:'read',toolId:'text_lookup',
  inputSchema:{type:'object',properties:{text:{type:'string'}}}}]};

test('the sealed Codex handoff prefers only manual pins, and upgrades rebuild the guide',async()=>{
  const {editableNativeInstructions}=require('../packages/assembled-agent/src/package.ts');
  const {authoringWorkspace}=require('../workspace.ts');
  const root=await mkdtemp(join(tmpdir(),'studio-preferences-'));
  const old=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  const cfg={...config,useRuntimeNative:true};
  const catalog={skills:[{...options.skills[0],label:'编排手册'}, {id:'other',description:'irrelevant entry'}],
    mcpTools:[{...options.mcpTools[0],label:'文本核对',connectionKey:'private fixture'}]};
  const source='export function run(job){return {kind:"finish",output:{answer:"done"}}}';
  const generated={source,nativeInstructions:'核对材料 📝',inputFields:[],resultFields:[{name:'answer',description:'结果',type:'string'}],cases:[]};
  try{
    const resources=checkedResources(cfg,refs,catalog,{skills:cfg.skills,mcpTools:cfg.mcpTools});
    const path=join(root,'v1');
    const {packageDigest}=await seal(path,cfg,resources,generated,compile(source));
    const snapshot=await executableSnapshot(path,packageDigest,catalog);
    for(const word of ['优先使用','编排手册','公开目录说明','文本核对','核对文本','lookup@1.0.0'])
      assert.ok(snapshot.nativeInstructions.includes(word),word);
    assert.doesNotMatch(snapshot.nativeInstructions,/private fixture|irrelevant entry/);
    const files=await readSnapshot(path,packageDigest);
    assert.deepEqual(JSON.parse(files.get('resources.lock.json')),refs);
    const business=editableNativeInstructions(JSON.parse(files.get('build.json')));
    assert.equal(business,generated.nativeInstructions);
    assert.equal((await authoringWorkspace(cfg.agentId,[],{digest:packageDigest,path})).sourceFiles
      .find(f=>f.path==='agent/native-instructions.md').content,business);
    assert.deepEqual(checkedResources(cfg,refs,catalog,{skills:cfg.skills}).preferences.map(p=>p.kind),['Skill']);
    const next=join(root,'v2');
    const empty=checkedResources(cfg,refs,catalog,{skills:[],mcpTools:[]});
    const v2=await seal(next,cfg,empty,{...generated,nativeInstructions:business},compile(source));
    assert.equal((await executableSnapshot(next,v2.packageDigest,catalog)).nativeInstructions,business);
    assert.equal(editableNativeInstructions({nativeInstructions:'老版本'}),'老版本');
  }finally{
    if(old===undefined)delete process.env.MG_ASSEMBLY_IMAGE;else process.env.MG_ASSEMBLY_IMAGE=old;
    await rm(root,{recursive:true,force:true});
  }
});

test('reference archive contains only exact public pins and fixture checks use public tool schemas',async()=>{
  const workspace=await mkdtemp(join(tmpdir(),'studio-resource-lock-'));
  const before=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  try{
    const preview=checkedResources(config,refs,options);
    assert.equal(preview.skills[0].content,'公开目录说明');
    assert.deepEqual(preview.mcpTools[0].inputSchema,options.mcpTools[0].inputSchema);
    assert.throws(()=>checkedResources(config,{...refs,skills:[{...pin,content:'unexpected skill body'}]}));
    assert.throws(()=>checkedResources({...config,skills:['other@1.0.0']},refs));
    const path=join(workspace,'candidate');
    const source='export function run(job){return {kind:"finish",output:{answer:job.input.brief}}}';
    const generated={source,inputFields:[],resultFields:[{name:'answer',type:'string',description:'结果'}],cases:[]};
    const {packageDigest}=await seal(path,config,preview,generated,compile(source));
    const bytes=(await readSnapshot(path,packageDigest)).get('resources.lock.json');
    assert.deepEqual(JSON.parse(bytes.toString('utf8')),refs);
    const snapshot=await executableSnapshot(path,packageDigest,options);
    assert.equal(snapshot.resources.mcpTools[0].effect,'read');
    assert.equal(snapshot.resources.mcpTools[0].toolId,'text_lookup');
    await assert.rejects(executableSnapshot(path,packageDigest,{skills:options.skills}),/缺少此 MCP 引用/);
    await assert.rejects(executableSnapshot(path,packageDigest,{...options,mcpTools:[{...options.mcpTools[0],digest:'f'.repeat(64)}]}),/缺少此 MCP 引用/);
    const old={skills:[{...pin,content:'旧版本随包正文',digest:skillBundleDigest('旧版本随包正文')}],mcpTools:[]};
    const oldDir=join(workspace,'legacy');
    const legacy=await seal(oldDir,{...config,mcpTools:[]},old,generated,compile(source));
    assert.deepEqual((await executableSnapshot(oldDir,legacy.packageDigest)).resources,old);
  }finally{
    if(before===undefined)delete process.env.MG_ASSEMBLY_IMAGE;else process.env.MG_ASSEMBLY_IMAGE=before;
    await rm(workspace,{recursive:true,force:true});
  }
});

test('a recommended public resource can be bound in the reviewed draft and releases its matching pending requirement',async()=>{
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-catalog-proposal-'));
  const selection={input:'核对工具',owner:'platform',source:'authorized_resource',resource:'lookup@1.0.0'};
  const response={kind:'draft',config,question:null,reply:'请确认核对工具',inputBindings:[selection]};
  const runner={run:async()=>({lastMessage:JSON.stringify(response)})};
  const base={description:'创建一个文本核对智能体',resourceOverrides:{},workspacePath,options,runner};
  try{
    const proposed=await proposeConfig({...base,config:{...config,skills:[],mcpTools:[]}});
    assert.equal(proposed.kind,'draft');
    assert.deepEqual(proposed.config.mcpTools,['lookup@1.0.0']);
    const pending={requirement:'使用指定的外部资源',reason:'需要绑定核对工具',resource:'lookup@1.0.0'};
    const restored=await proposeConfig({...base,config,pendingRequirement:pending,resourceOverrides:{mcpTools:config.mcpTools}});
    assert.equal(restored.kind,'draft');
    const legacy={requirement:pending.requirement,reason:pending.reason};
    const messages=[{role:'user',content:'请创建一个智能体，必须使用 lookup@1.0.0。'},
      {role:'assistant',content:legacy.requirement+'\n'+legacy.reason+'\n请确认。'},{role:'user',content:'继续整理'}];
    assert.equal((await proposeConfig({...base,config,messages,pendingRequirement:legacy})).kind,'draft');
    const withdrawn=await proposeConfig({...base,config:{...config,mcpTools:[]},pendingRequirement:pending,resourceOverrides:{mcpTools:[]}});
    assert.equal(withdrawn.kind,'partial');
    assert.equal(withdrawn.blocker.resource,'lookup@1.0.0');
  }finally{await rm(workspacePath,{recursive:true,force:true});}
});

test('knowledge retrieval binds its public provider only when required and respects manual grants',async()=>{
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-knowledge-proposal-'));
  const before=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  const retrieve='knowledge.retrieve',list='knowledge.datasets.list';
  const inputSchema={type:'object',properties:{query:{type:'string'},datasetIds:{type:'array',items:{type:'string'}}},required:['query','datasetIds']};
  const resultSchema={type:'object',properties:{evidence:{type:'array',items:{type:'string'}}},required:['evidence']};
  const catalog={datasets:[{id:'kb',available:true}],capabilities:[retrieve,list].map(id=>({id,available:true,availability:{test:false,production:true},
    ...(id===retrieve&&{effect:'read',inputSchema,resultSchema})}))};
  const candidate={...config,skills:[],mcpTools:[],datasetIds:['kb'],capabilities:[]};
  const propose=async(use,overrides={},suggested=[],options=catalog)=>{
    const body={kind:'draft',config:{...candidate,capabilities:suggested},knowledgeUse:use,inputBindings:[],reply:'请核对'};
    return proposeConfig({description:'创建一个资料助手',config:candidate,workspacePath,resourceOverrides:overrides,options,
      runner:{run:async()=>({lastMessage:JSON.stringify(body)})}});
  };
  try{
    const draft=(await propose('retrieve')).config;
    assert.deepEqual(draft.capabilities,[retrieve]);
    const selected=publicCapabilityCatalog(catalog.capabilities,draft.capabilities);
    const pkg=join(workspacePath,'candidate');
    const source='export function run(){return {kind:"finish",output:{answer:"done"}}}';
    const generated={source,inputFields:[],resultFields:[{name:'answer',type:'string',description:'结果'}],cases:[]};
    const {packageDigest}=await seal(pkg,draft,{format:refs.format,skills:[],mcpTools:[]},generated,compile(source),undefined,selected);
    const snapshot=await executableSnapshot(pkg,packageDigest);
    assert.deepEqual(snapshot.config.datasetIds,['kb']);
    assert.deepEqual(snapshot.capabilityCatalog,[{capability:retrieve,effect:'read',inputSchema,resultSchema}]);
    const action={kind:'capability',capability:retrieve,input:{query:'fixture'}};
    const authorized={capabilities:[retrieve],catalog:snapshot.capabilityCatalog,datasetIds:['kb']};
    assert.deepEqual(capabilityParameters(action,authorized),{query:'fixture',datasetIds:['kb']});
    assert.throws(()=>capabilityParameters(action,{...authorized,datasetIds:[]}),/超出工单/);
    const denied=await propose('retrieve',{capabilities:[]},[retrieve]);
    assert.equal(denied.kind,'draft_issue');
    assert.match(denied.reply,/手动.*知识检索/);
    assert.equal((await propose('retrieve',{datasetIds:[]})).kind,'clarification');
    assert.match((await propose('retrieve',{},[],{...catalog,capabilities:[]})).reply,/尚未公布.*知识检索/);
    assert.deepEqual((await propose('catalog',{},[list,retrieve])).config.capabilities,[list]);
    assert.deepEqual((await propose('none')).config.capabilities,[]);
  }finally{
    if(before===undefined)delete process.env.MG_ASSEMBLY_IMAGE;else process.env.MG_ASSEMBLY_IMAGE=before;
    await rm(workspacePath,{recursive:true,force:true});
  }
});

test('first draft resolves only unique selected catalog references and corrects an unclear binding in the same turn',async()=>{
  const workspacePath=await mkdtemp(join(tmpdir(),'studio-editorial-first-turn-'));
  const retrieve='knowledge.retrieve',skill='editorial@1.0.0',kb='kb-id';
  const formal={available:true,availability:{test:false,production:true}};
  const options={skills:[{id:skill,resourceId:'editorial',label:'编辑 Skill',version:'1.0.0',...formal}],
    datasets:[{id:kb,label:'编辑资料库',...formal},{id:'unselected',label:'其他知识库',...formal}],
    capabilities:[{id:retrieve,label:'知识检索',version:'1.1.0',...formal}]};
  const selected={skills:[skill],datasetIds:[kb],mcpTools:[]};
  const project={...config,...selected,capabilities:[]};
  const brief='创建编辑资料检索助手。用已选的编辑 Skill 和知识库，通过 knowledge.retrieve 检索库内资料。固定用例模拟检索回执。';
  const binding=(input,resource)=>({input,resource,source:'authorized_resource',owner:'platform'});
  const propose=async(bindings,catalog=options)=>{
    const prompts=[];
    const result=await proposeConfig({description:brief,config:project,resourceOverrides:selected,options:catalog,workspacePath,
      runner:{run:async({prompt})=>{
        prompts.push(prompt);
        return {lastMessage:JSON.stringify({kind:'draft',knowledgeUse:'retrieve',config:project,
          inputBindings:bindings[Math.min(prompts.length-1,bindings.length-1)]})};
      }}});
    return {result,prompts};
  };
  try{
    const aliases=[binding('编辑规范','editorial'),binding('业务资料','编辑资料库'),binding('检索证据','knowledge.retrieve@1.1.0')];
    const first=await propose([aliases]);
    assert.equal(first.result.kind,'draft');
    assert.equal(first.prompts.length,1);
    assert.deepEqual(first.result.config.capabilities,[retrieve]);
    const correct=await propose([[binding('业务资料','无法识别')],aliases]);
    assert.equal(correct.result.kind,'draft');
    const repair=correct.prompts[1].split('具体原因：').at(-1).split('原交付：')[0];
    for(const term of ['inputBindings[0].resource','无法识别',kb,skill,retrieve,'正式'])assert.ok(repair.includes(term),term);
    const ambiguous={...options,datasets:[...options.datasets,{id:'other',label:'编辑资料库',...formal}]};
    for(const [resource,catalog] of [['其他知识库',options],['editorial@9.0.0',options],['编辑资料库',ambiguous],[null,options]]){
      const blocked=await propose([[binding('查证资料',resource)]],catalog);
      assert.equal(blocked.result.kind,'draft_issue');
      assert.match(blocked.result.reply,/查证资料/);
      assert.equal(blocked.result.question,undefined);
    }
  }finally{await rm(workspacePath,{recursive:true,force:true});}
});

test('read-tool fixtures follow the catalog result envelope and exact decoded fields in real and simulated mode',async()=>{
  const dir=await mkdtemp(join(tmpdir(),'studio-catalog-receipt-'));
  const before=process.env.MG_ASSEMBLY_IMAGE;
  process.env.MG_ASSEMBLY_IMAGE='sha256:'+'a'.repeat(64);
  const schema={type:'object',properties:{characterCount:{type:'integer',minimum:0}},required:['characterCount'],additionalProperties:false};
  const catalog={...options,mcpTools:[{...options.mcpTools[0],resultContract:{encoding:'json-text',path:['content',0,'text'],schema}}]};
  const envelope=data=>({content:[{type:'text',text:JSON.stringify(data)}]});
  const fixture=(name,mode,value)=>({name,required:true,inputJson:'{"brief":"abc"}',files:[],replies:[{kind:'mcp',valueJson:JSON.stringify({mode,value})}],
    expect:[{path:'/output/answer',operator:'equals',valueJson:'"done"'}]});
  try{
    const generated={source:'export function run(job){return {kind:"finish",output:{answer:"done"}}}',
      inputFields:[],resultFields:[{name:'answer',type:'string',description:'结果'}],
      cases:[fixture('valid','real',envelope({characterCount:3})),fixture('flat','simulated',{characterCount:3}),
        fixture('renamed','real',envelope({chars:3})),fixture('invalid-json','simulated',{content:[{type:'text',text:'invalid'}]})]};
    const path=join(dir,'candidate');
    const {packageDigest}=await seal(path,config,refs,generated,compile(generated.source));
    const isolated=async({job})=>job.reply?{kind:'finish',output:{answer:job.reply.id==='lookup'?'done':'unrecognized'}}:
      {kind:'mcp',id:'lookup@1.0.0',input:{text:'abc'},state:{}};
    const run=resourceOptions=>runAssertions({packagePath:path,expectedDigest:packageDigest,workspacePath:dir,isolated,resourceOptions});
    const results=await run(catalog);
    assert.deepEqual(results.map(row=>row.passed),[true,false,false,false]);
    assert.match(results[1].message,/content\/0\/text/);
    assert.match(results[2].message,/characterCount/);
    assert.match(results[3].message,/JSON/);
    assert.deepEqual((await run({...catalog,mcpTools:[{...catalog.mcpTools[0],effect:'external_write'}]})).map(row=>row.passed),
      [true,true,false,true]);
    assert.deepEqual((await run(options)).map(row=>row.passed),[true,true,true,true]);
  }finally{
    if(before===undefined)delete process.env.MG_ASSEMBLY_IMAGE;else process.env.MG_ASSEMBLY_IMAGE=before;
    await rm(dir,{recursive:true,force:true});
  }
});

test('native knowledge retrieval needs no pinned datasets or legacy capability',async()=>{
 const workspacePath=await mkdtemp(join(tmpdir(),'native-kb-'));
 try{
   const candidate={...config,skills:[],mcpTools:[],datasetIds:[],capabilities:[]};
   const body={kind:'draft',config:candidate,knowledgeUse:'retrieve',inputBindings:[],reply:'请核对'};
   const answer=await proposeConfig({description:'按任务检索公司资料',config:{...candidate,useRuntimeNative:true},workspacePath,
     options:{datasets:[],capabilities:[]},runner:{run:async()=>({lastMessage:JSON.stringify(body)})}});
   assert.deepEqual(answer.config.datasetIds,[]);
   assert.deepEqual(answer.config.capabilities,[]);
 }finally{await rm(workspacePath,{recursive:true,force:true});}
});
