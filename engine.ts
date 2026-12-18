import { join } from 'node:path';
import { createHash } from 'node:crypto';
import { appendFileSync } from 'node:fs';
import { proposeConfig, generateCandidate } from './packages/assembled-agent/src/generator.js';
import { editableNativeInstructions, readSnapshot } from './packages/assembled-agent/src/package.js';
import { runAssertions } from './packages/assembled-agent/src/examples.js';
import type { PreviousCandidate } from './packages/assembled-agent/src/types.js';
import { authoringWorkspace, mergeWorkspace, publicMaterial,sensitive } from './workspace.js';

function dialogueCatalog(options:Record<string,any>,config:Record<string,any>,messages:{content:string}[]){
  const result={...options};
  const important=new Set<object>();
  const categories=['skills','mcpTools','datasets','capabilities'];
  for(const [category,field] of [['skills','skills'],['mcpTools','mcpTools'],['datasets','datasetIds'],['capabilities','capabilities']]){
    const selected=new Set(config[field]??[]);
    result[category]=(options[category]??[]).map((item:Record<string,any>)=>{
      const {id,label,name,version,description,effect,available,availability,toolId,inputSchema,outputSchema,resultContract,agentId,resultSchema}=item;
      const request=messages.at(-1)?.content??'';
      const named=request.includes(id)||Boolean((label||name)&&request.includes(label||name));
      const text=typeof description==='string'&&!selected.has(id)&&!named&&description.length>320?description.slice(0,320)+'…':description;
      const relevant=selected.has(id)||named||category==='capabilities'&&id==='knowledge.retrieve'&&config.datasetIds?.length>0;
      const row={id,label:label??name,version,description:text,effect,available,availability,
        ...(category==='mcpTools'&&relevant&&{toolId,inputSchema,outputSchema,resultContract}),
        ...(category==='capabilities'&&relevant&&{agentId,inputSchema,resultSchema})};
      if(relevant)important.add(row);
      return row;
    });
  }
  // Keep large catalogs browsable in the desktop. The dialogue receives all summaries when they fit,
  // then prioritizes current bindings and resources explicitly named in the latest message.
  const bytes=(value:unknown)=>Buffer.byteLength(JSON.stringify(value));
  const budget=192*1024;
  if(categories.reduce((sum,key)=>sum+bytes(result[key]),0)>budget){
    const omitted:Record<string,number>={};
    let remaining=budget;
    const rows=categories.flatMap(key=>result[key].map((row:Record<string,unknown>)=>({key,row})));
    rows.sort((a,b)=>Number(important.has(b.row))-Number(important.has(a.row)));
    for(const key of categories)result[key]=[];
    for(const {key,row} of rows){
      let compact=important.has(row)?row:{...row,description:typeof row.description==='string'?row.description.slice(0,80):undefined};
      if(important.has(row)&&bytes(compact)+1>remaining){
        const {inputSchema,outputSchema,resultContract,resultSchema,...summary}=row;
        compact={...summary,schemasOmitted:Boolean(inputSchema||outputSchema||resultContract||resultSchema)};
      }
      const cost=bytes(compact)+1;
      if(cost<=remaining){result[key].push(compact);remaining-=cost;}
      else omitted[key]=(omitted[key]??0)+1;
    }
    if(Object.keys(omitted).length)result.catalogOmissions={counts:omitted,note:'目录较大，本轮保留已选和点名资源。可在桌面查看完整目录或提供所需资源的标识。'};
  }
  return result;
}

async function main(){
  const buffers:Buffer[]=[];
  for await(const chunk of process.stdin) buffers.push(Buffer.from(chunk));
  const input=JSON.parse(Buffer.concat(buffers).toString('utf8'));
  const workspacePath=input.work;
  const onProgress=input.progressFile ? (message:string)=>{
    const safe=message.split(/未通过。|需要重建业务源码。/u)[0];
    appendFileSync(input.progressFile,JSON.stringify(safe.slice(0,200))+'\n');
  } : undefined;
  if(input.action==='inspectPackage') {
    const snapshot=await readSnapshot(input.path,input.digest,true);
    const entries=[...snapshot.keys()].sort();
    const metadata=(path:string,index:number)=>{
      const bytes=snapshot.get(path)!;
      let text=!bytes.includes(0);
      if(text) try { new TextDecoder('utf-8',{fatal:true}).decode(bytes); } catch { text=false; }
      return {path,index,bytes:bytes.length,text,sha256:createHash('sha256').update(bytes).digest('hex')};
    };
    if(input.index===null) return {packageDigest:input.digest,files:entries.map(metadata)};
    const path=entries[input.index];
    if(!path) return {missing:true};
    const file=metadata(path,input.index);
    const content=file.text?publicMaterial({path,content:snapshot.get(path)!.toString('utf8')}).content:null;
    const characters=content===null?[]:Array.from(content);
    const pageSize=32768;
    const pages=Math.max(1,Math.ceil(characters.length/pageSize));
    const page=input.page??0;
    if(page>=pages)return {missing:true};
    return {packageDigest:input.digest,...file,page,pages,
      content:content===null?null:characters.slice(page*pageSize,(page+1)*pageSize).join('')};
  }
  if(input.action==='verify') {
    const snapshot=await readSnapshot(input.path,input.digest);
    return JSON.parse(snapshot.get('assembly.json')!.toString('utf8'));
  }
  if(input.action==='check') {
    return runAssertions({packagePath:input.path,expectedDigest:input.digest,workspacePath,resourceOptions:input.resourceOptions});
  }
  if(input.action==='classifyWorkspacePreviews')return {sensitivePaths:input.files.filter(sensitive).map((f:{path:string})=>f.path)};
  if(input.action==='mergeWorkspace') return mergeWorkspace(input.current,input.files);
  const key=input.agentId??input.project?.agentId??input.config?.agentId;
  const {workspace,snapshot,sourceFiles,assets,skillAssets}=await authoringWorkspace(key,input.materials??[],input.previous);
  if(input.action==='workspaceSources') return sourceFiles;
  if(input.action==='propose') {
    const project=input.project;
    const description=project.description||input.messages?.filter((m:{role:string})=>m.role==='user').at(-1)?.content||'';
    const choices={...project.resourceOverrides,...(typeof project.config?.useRuntimeNative==='boolean'&&{useRuntimeNative:project.config.useRuntimeNative})};
    const prior=snapshot?JSON.parse(snapshot.get('assembly.json')!.toString('utf8')):undefined;
    const useBaseline=prior&&(!project.draft?.config||project.draft.basePackageDigest!==input.previous.digest);
    const baseline=useBaseline?Object.fromEntries(['skills','mcpTools','datasetIds','capabilities'].map(k=>[k,prior[k]??[]])):{};
    const config={useRuntimeNative:true,...project.config,...project.draft?.config,...baseline,...choices,agentId:project.agentId,
      version:project.version,displayName:project.displayName,description};
    const options={...dialogueCatalog(input.options,config,input.messages??[]),platformContract:input.platformRules};
    return proposeConfig({description,assemblyAction:project.assemblyAction,messages:input.messages,pendingRequirement:project.draft?.pendingRequirement??undefined,resourceOverrides:project.resourceOverrides,
      config,options,bindingCatalog:input.options,workspacePath,workspace,onProgress});
  }
  if(input.action!=='generate') throw new Error('未知装配操作');
  let previous:PreviousCandidate|undefined;
  if(snapshot) {
    const get=(name:string)=>snapshot.get(name)!.toString('utf8');
    const prior=JSON.parse(get('assembly.json')), build=JSON.parse(get('build.json'));
    previous={version:prior.version,packageDigest:input.previous.digest,source:get('src/business.ts'),cases:get('tests/cases.json'),
      nativeInstructions:editableNativeInstructions(build),inputSchema:get('schemas/input.schema.json'),resultSchema:get('schemas/result.schema.json'),
      scripts:[...snapshot].filter(([path])=>path.startsWith('scripts/')).map(([path,bytes])=>publicMaterial({path,content:bytes.toString('utf8')})),
      feedback:input.instruction,assertions:[],findings:[]};
  }
  const sealed=await generateCandidate({workspacePath,workspace,toolResults:input.platformRules?.transactions?.toolResults,uploadedAssets:assets,skillAssets,config:input.config,packagePath:input.path,resources:input.resources,previous,
    requestedChange:input.instruction,capabilityCatalog:input.options.capabilities,resourceOptions:input.options,manualResources:input.resourceOverrides,nativeAvailable:input.options.runtimeNative?.available,onProgress});
  onProgress?.('正在检查封存包和交付接口');
  const report=await runAssertions({packagePath:input.path,expectedDigest:sealed.packageDigest,workspacePath:join(workspacePath,'checks'),resourceOptions:input.options});
  const failed=report.filter(row=>row.required&&!row.passed);
  if(failed.length) throw new Error('固定用例未通过：'+failed.map(row=>row.name+'（'+row.message+'）').join('、'));
  return {...sealed,report};
}
main().then(result=>process.stdout.write(JSON.stringify(result))).catch(e=>{process.stderr.write(String(e.message));process.exitCode=1;});
