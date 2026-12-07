import { Type } from '@sinclair/typebox';
import { Value } from '@sinclair/typebox/value';
import { workOrderCapabilities, type PlatformInputSource } from '../../agent-protocol/src/work-order-capabilities.js';
import { checkAgentRequirements, quotedRuntimeLimitation, runtimeInputQuestionIssue, RuntimeContractError } from './runtime-requirements.js';
import { object } from './types.js';

const sources=workOrderCapabilities.inputs;
export const AssemblyInputBindings=Type.Array(Type.Object({
  input:Type.String({minLength:1,maxLength:400,description:'必需输入的用途或名称，不含实际值。'}),
  owner:Type.Union([Type.Literal('user'),Type.Literal('platform'),Type.Literal('runtime')]),
  source:Type.Union((Object.keys(sources) as PlatformInputSource[]).map(key=>Type.Literal(key))),
  resource:Type.Union([Type.String({minLength:1,maxLength:240}),Type.Null()]),
},{additionalProperties:false}),{maxItems:128});

type BindingScope={useRuntimeNative?:unknown;workOrderScriptPaths?:unknown;skills?:unknown;mcpTools?:unknown;datasetIds?:unknown;capabilities?:unknown};

function selectedResources(scope:BindingScope) {
  return new Set<string>([scope.skills,scope.mcpTools,scope.datasetIds,scope.capabilities].flatMap(value=>Array.isArray(value)?value:[]));
}

function resourceIndex(catalog:unknown){
  const aliases=new Map<string,Set<string>>();
  const availability=new Map<string,string>();
  if(object(catalog))for(const category of ['skills','mcpTools','datasets','capabilities']){
    const entries=catalog[category];
    if(!Array.isArray(entries))continue;
    for(const entry of entries){
      if(!object(entry)||typeof entry.id!=='string')continue;
      const id=entry.id,version=typeof entry.version==='string'?entry.version:undefined;
      const short=version&&id.endsWith('@'+version)?id.slice(0,-version.length-1):id;
      for(const alias of [id,short,entry.token,entry.resourceId,entry.label,entry.name,version&&short+'@'+version]){
        if(typeof alias!=='string'||!alias)continue;
        const matches=aliases.get(alias)??new Set<string>();
        matches.add(id);aliases.set(alias,matches);
      }
      const env=entry.availability;
      if(object(env)&&env.production===true&&env.test!==true)
        availability.set(id,env.test===false?'正式可用，测试不可用':'正式可用，测试尚未核实');
    }
  }
  return {aliases,availability};
}

export class ResourceBindingError extends RuntimeContractError {
  constructor(detail:string,readonly summary:string){super(detail);}
}

/** An author-side declaration, never a resource grant or a field in the sealed package. */
export function checkAssemblyInputBindings(raw:unknown,scope:BindingScope,nativeAvailable?:boolean,candidate?:BindingScope,catalog?:unknown,packagePaths:readonly string[]=[]) {
  // New provider schemas require the array. Persisted earlier author responses have no declaration.
  if(raw===undefined)return;
  if(!Value.Check(AssemblyInputBindings,raw))
    throw new RuntimeContractError('必需输入来源无法与中台能力表匹配。请使用能力表中的来源和归属；未接入的能力请说明缺口。');
  const grants=selectedResources(scope);
  const {aliases,availability}=resourceIndex(catalog);
  for(const [index,item] of raw.entries()){
    const source=sources[item.source];
    if(item.owner!==source.owner)
      throw new RuntimeContractError('必需输入的提供方与所选来源不符。'+source.description);
    // An uploaded file is already present. Its path is not a resource grant.
    const localPath=item.resource?.replace(/^(?:\/work\/)?inputs\/package\//,'');
    const packaged=item.source==='package_script' && packagePaths.some(path=>
      /\.(?:py|sh|[cm]?js)$/i.test(path) && (!localPath || localPath===path || 'scripts/'+localPath===path));
    if(item.source==='authorized_resource'){
      const ref=item.resource?.trim();
      if(!ref||!grants.has(ref)){
        const matches=ref?aliases.get(ref):undefined;
        const [id]=matches??[];
        if(!id||matches?.size!==1||!grants.has(id)){
          const why=!ref?'没有填写资源标识':matches&&matches.size>1?'对应多个目录项':id?'对应的目录项未在本轮选择中':'无法对应到已公布的目录项';
          const allowed=[...grants].map(key=>availability.has(key)?key+'（'+availability.get(key)+'）':key).join('、');
          const field='inputBindings['+index+'].resource';
          const summary='草稿中“'+item.input+'”的资源引用'+why+'。本轮未形成可确认的草稿。';
          throw new ResourceBindingError(field+'（'+item.input+'）的值 '+JSON.stringify(item.resource)+' '+why+'。本轮选择的准确 ID：'+(allowed||'无')+
            '。按实际选择重新填写字段。正式端可用的已选引用可编写离线用例，测试端缺失仅影响真实试跑。',summary);
        }
      }
    }else if(item.resource!==null && !packaged){
      throw new RuntimeContractError('只有已授权的外部资源使用资源标识。中台内置来源由能力表确定。');
    }
    if(item.source==='package_script'&&(scope.useRuntimeNative===false||nativeAvailable===false))
      throw new RuntimeContractError('运行随包脚本需要已启用且可用的原生会话。当前工作模式或节点尚未提供该能力。');
    if(item.source==='package_script'&&candidate&&!packaged&&!(Array.isArray(candidate.workOrderScriptPaths)&&candidate.workOrderScriptPaths.length))
      throw new RuntimeContractError('流程依赖随包脚本结果，却没有为本包声明需执行的脚本路径。请核对实际脚本。');
    // A label such as "protected stdin" cannot become a platform feature by declaring
    // its source to be "work_order_context", or a user field by declaring "user_input".
    if(item.source!=='authorized_resource')checkAgentRequirements(scope.useRuntimeNative===true,'通过'+item.input+'取得本项必需输入');
    if(item.owner==='user'){
      const issue=runtimeInputQuestionIssue('请提供'+item.input);
      if(issue)throw new RuntimeContractError(issue);
    }
  }
}

/** For a refusal based on platform capability, the operator sees the checked platform fact.
 * A model-written explanation is not evidence for extra prerequisites. */
export class UnverifiedPlatformObjection extends RuntimeContractError {}

export function unboundResource(quote:unknown,scope:BindingScope,bindings:unknown,catalog?:unknown){
  if(typeof quote!=='string'||!Value.Check(AssemblyInputBindings,bindings))return;
  const grants=selectedResources(scope);
  const {aliases}=resourceIndex(catalog);
  for(const item of bindings){
    if(item.source!=='authorized_resource'||item.owner!=='platform'||!item.resource||!quote.includes(item.resource))continue;
    const ref=item.resource.trim(),matches=aliases.get(ref);
    if(grants.has(ref)||matches&&matches.size!==1)continue;
    const [canonical]=matches??[ref];
    if(!grants.has(canonical))return canonical;
  }
}

export function checkedAssistantAnswer(reply:string,quote:unknown,request:string,scope:BindingScope,nativeAvailable?:boolean,bindings?:unknown,catalog?:unknown) {
  const platform=/中台|平台|接口|工具|资源目录|运行时|\b(?:platform|api|tool|runtime)\b/iu;
  const blocked=/(?:无法|不能|不可|未能|不支持|本轮未|暂未|尚未|因此未|无法继续).{0,14}(?:装配|组装|封装|封存|生成|创建|实现|执行|运行|完成)|(?:装配|生成|封装).{0,12}(?:受阻|被阻塞)|(?:必须新增|必须先提供|只能依赖).{0,25}(?:专用接口|专属接口)|\b(?:cannot|unable to) (?:assemble|build|generate|implement|run|execute)\b/iu;
  if(quote==null){
    const explanation=/(?:为什么|为何|怎么理解|什么意思|解释|分析|原因|\bwhy\b)/iu.test(request);
    const current=reply.replace(/“[^”]*”|「[^」]*」/gu,'').split(/[。；;，,！？!?\n]/u)
      .filter(clause=>!(explanation&&/(?:上次|此前|上轮|先前|当时|曾经|previously)/iu.test(clause)));
    if(!platform.test(reply)||!current.some(clause=>blocked.test(clause)))return reply;
  }
  if(typeof quote==='string'&&quote.trim()&&request.includes(quote)){
    const reason=quotedRuntimeLimitation(request,quote);
    if(reason)return reason;
    const sentence=request.split(/[。；;！？!?\n]/u).find(part=>part.includes(quote.trim().replace(/[。；;！？!?]+$/u,'')));
    if(!sentence||/(?:不必|无需|不要|不用|去掉|删除|取消|移除|不再|可选)|\b(?:optional|without|omit|remove)\b/iu.test(sentence))
      throw new RuntimeContractError('引用的原句没有把该项列为当前必需条件。请按用户最新的要求整理。');
    if((scope.useRuntimeNative===false||nativeAvailable===false)&&/(?:使用|运行|启用|调用).{0,10}(?:原生会话|随包脚本)/u.test(quote))
      return '本单执行随包脚本需要已开启且可用的原生会话。'+(scope.useRuntimeNative===false?'本包当前关闭了原生会话。':'当前节点的原生运行时不可用。');
    if(unboundResource(quote,scope,bindings,catalog))return '本包当前未绑定用户指定的外部资源。使用该资源前需要在装配时确认相应授权。';
  }
  throw new UnverifiedPlatformObjection('装配助手尚未将所述阻塞对应到用户明确要求的接口和中台的实际限制。请按当前授权的文件、脚本和运行能力重新整理；确有业务前提时说明具体依据。');
}
