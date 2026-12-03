import { join } from 'node:path';
import { proposeConfig, generateCandidate } from './packages/assembled-agent/src/generator.js';
import { readSnapshot } from './packages/assembled-agent/src/package.js';
import { runAssertions } from './packages/assembled-agent/src/examples.js';
import type { PreviousCandidate } from './packages/assembled-agent/src/types.js';
import { authoringWorkspace, mergeWorkspace } from './workspace.js';

async function main(){
  const buffers:Buffer[]=[];
  for await(const chunk of process.stdin) buffers.push(Buffer.from(chunk));
  const input=JSON.parse(Buffer.concat(buffers).toString('utf8'));
  const workspacePath=input.work;
  if(input.action==='verify') {
    const snapshot=await readSnapshot(input.path,input.digest);
    return JSON.parse(snapshot.get('assembly.json')!.toString('utf8'));
  }
  if(input.action==='check') {
    return runAssertions({packagePath:input.path,expectedDigest:input.digest,workspacePath});
  }
  if(input.action==='mergeWorkspace') return mergeWorkspace(input.current,input.files);
  const key=input.agentId??input.project?.agentId??input.config?.agentId;
  const {workspace,snapshot,sourceFiles}=await authoringWorkspace(key,input.materials??[],input.previous);
  if(input.action==='workspaceSources') return sourceFiles;
  if(input.action==='propose') {
    const options={...input.options,capabilities:input.options.capabilities.map(
      ({id,label,description,effect,version}:Record<string,unknown>)=>({id,label,description,effect,version}))};
    const project=input.project;
    const description=project.description||input.messages?.filter((m:{role:string})=>m.role==='user').at(-1)?.content||'';
    const choices=Object.fromEntries(['skills','mcpTools','capabilities','datasetIds','useRuntimeNative']
      .filter(k=>Object.hasOwn(project.config??{},k)).map(k=>[k,project.config[k]]));
    return proposeConfig({description,messages:input.messages,pendingRequirement:project.draft?.pendingRequirement??undefined,
      config:{useRuntimeNative:true,...project.config,...project.draft?.config,...choices,agentId:project.agentId,version:project.version,
        displayName:project.displayName,description},options,workspacePath,workspace});
  }
  if(input.action!=='generate') throw new Error('未知装配操作');
  let previous:PreviousCandidate|undefined;
  if(snapshot) {
    const get=(name:string)=>snapshot.get(name)!.toString('utf8');
    const prior=JSON.parse(get('assembly.json')), build=JSON.parse(get('build.json'));
    previous={version:prior.version,packageDigest:input.previous.digest,source:get('src/business.ts'),cases:get('tests/cases.json'),
      nativeInstructions:build.nativeInstructions,inputSchema:get('schemas/input.schema.json'),resultSchema:get('schemas/result.schema.json'),
      scripts:[...snapshot].filter(([path])=>path.startsWith('scripts/')).map(([path,bytes])=>({path,content:bytes.toString('utf8')})),
      feedback:input.instruction,assertions:[],findings:[]};
  }
  const sealed=await generateCandidate({workspacePath,workspace,config:input.config,packagePath:input.path,resources:input.resources,previous,
    requestedChange:input.instruction,capabilityCatalog:input.options.capabilities,nativeAvailable:input.options.runtimeNative?.available});
  const report=await runAssertions({packagePath:input.path,expectedDigest:sealed.packageDigest,workspacePath:join(workspacePath,'checks')});
  const failed=report.filter(row=>row.required&&!row.passed);
  if(failed.length) throw new Error('固定用例未通过：'+failed.map(row=>row.name).join('、'));
  return {...sealed,report};
}
main().then(result=>process.stdout.write(JSON.stringify(result))).catch(e=>{process.stderr.write(String(e.message));process.exitCode=1;});
