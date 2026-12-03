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
    assert.equal(denied.kind,'clarification');
    assert.match(denied.question,/手动.*知识检索/);
    assert.equal((await propose('retrieve',{datasetIds:[]})).kind,'clarification');
    assert.match((await propose('retrieve',{},[],{...catalog,capabilities:[]})).question,/尚未公布.*知识检索/);
    assert.deepEqual((await propose('catalog',{},[list,retrieve])).config.capabilities,[list]);
    assert.deepEqual((await propose('none')).config.capabilities,[]);
  }finally{
    if(before===undefined)delete process.env.MG_ASSEMBLY_IMAGE;else process.env.MG_ASSEMBLY_IMAGE=before;
    await rm(workspacePath,{recursive:true,force:true});
  }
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
