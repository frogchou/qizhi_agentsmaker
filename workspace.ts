import { readFile } from 'node:fs/promises';
import {basename} from 'node:path';
import { createHash } from 'node:crypto';
import { containsCredential, privateProjectPath, privateName } from './packages/agent-protocol/src/project-file-policy.js';
import { editableNativeInstructions, readSnapshot } from './packages/assembled-agent/src/package.js';
import type { AssemblyWorkspaceContext } from './packages/assembled-agent/src/draft-workspace-context.js';

export type Material={path:string;content:string;assetFile?:string;sha256?:string;bytes?:number;binary?:boolean;sensitive?:boolean;truncated?:boolean};
const configName=/(?:^|\/)(?:agent-config[.-][\w.-]+|(?:\.env(?:\.[\w-]+)*|(?:[\w-]+\.)?(?:config|settings|credentials?|secrets?|tokens?|auth|api[_-]?keys?)(?:\.[\w-]+)*\.(?:json|ya?ml|toml|ini|env|cfg|conf|properties|txt)))$/i;
const keyName=/(?:key|secret|token|password|passwd|pwd|authorization|credential|密钥|秘钥|密码)$/i;
export function sensitive({path,content}:Material) {
  return configName.test(path)||privateProjectPath(path)||containsCredential(path,content)||
    /(?:^|[^\w])["']?(?:key|密钥|秘钥|密码)["']?\s*[:=]\s*["']?\S/im.test(content);
}

// Keep raw bytes in the project and sealed package only. The model sees field names.
export function publicMaterial(file:Material):Material {
  const {path,content}=file;
  if(!sensitive(file)) return {path,content};
  const hidden='<随包配置>';
  if(/\.json$/i.test(path)) try {
    const data=JSON.parse(content);
    const masked=JSON.stringify(data,(key,value)=>keyName.test(key)||typeof value==='string'?hidden:value);
    if(!containsCredential(path,masked))return {path,content:masked};
  } catch { /* Fall through to line redaction. */ }
  if(configName.test(path)||privateProjectPath(path)) {
    const fields=Array.from(content.matchAll(/^\s*(?:export\s+)?([\w.-]+)\s*[:=]/gm),m=>m[1]+'='+hidden);
    return {path,content:fields.join('\n')||hidden};
  }
  if(content.includes('PRIVATE KEY-----'))return {path,content:hidden};
  return {path,content:content.split('\n').map(line=>sensitive({path,content:line})?hidden:line).join('\n')};
}

export function describeMaterial(file:Material) {
  return {...file,...(sensitive(file)?{sensitive:true}:{}),bytes:Buffer.byteLength(file.content),sha256:createHash('sha256').update(file.content).digest('hex')};
}

function checkedPath(value:unknown):string {
  if(typeof value!=='string' || !value || value.length>512 || /[\\<>:"|?*\x00-\x1f\x7f]/.test(value) || Buffer.from(value).toString('utf8')!==value)
    throw new Error('文件名需要使用有效的相对路径。');
  const parts=value.split('/');
  if(parts.length>16 || parts.some(p=>!p || p==='.' || p==='..' || p.trim()!==p || p.endsWith('.') || Buffer.byteLength(p)>200 ||
     /^(?:con|prn|aux|nul|conin\$|conout\$|com[1-9¹²³]|lpt[1-9¹²³])(?:\.|$)/i.test(p) || /^[^ .~]{1,6}~[1-9]\d*(?:\.[^ .]{1,3})?$/.test(p)))
    throw new Error('文件路径包含无效或保留的名称。');
  return value;
}

const excludedDirs=new Set(['.git','.hg','.svn','node_modules','bower_components','vendor','.venv','venv','dist','build','out','target','coverage','.next','.nuxt','.turbo','.cache','.pnpm','.pnpm-store','.yarn','__pycache__','.pytest_cache','.mypy_cache','.gradle','.terraform']);
const binaryExtension=/\.(?:7z|zip|gz|tgz|bz2|xz|rar|tar|jar|whl|exe|dll|so|dylib|o|a|obj|class|pyc|wasm|bin|pdf|docx?|xlsx?|pptx?|png|jpe?g|gif|webp|ico|bmp|tiff?|mp[34]|m4[av]|mov|avi|wav|ogg|flac|woff2?|ttf|otf|sqlite3?|db)$/i;
function skipReason(path:string,content:string) {
  const parts=path.toLowerCase().split('/'),leaf=parts.at(-1)!;
  if(privateProjectPath(path) && (privateProjectPath(parts.slice(0,-1).join('/'),true) || !configName.test(path) && !/\.(?:json|ya?ml|ini|cfg|env|toml|conf|properties|txt)$/i.test(leaf))) return '凭据或私有配置文件';
  if(parts.some(p=>excludedDirs.has(p)) || leaf==='.ds_store' || leaf==='thumbs.db') return '依赖、构建产物或缓存';
  if(binaryExtension.test(leaf)) return '二进制文件';
  if(Buffer.byteLength(content)>64*1024) return '单个文件超过 64 KiB';
  if(Buffer.from(content).toString('utf8')!==content || /[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]/.test(content)) return '不是有效的 UTF-8 文本';
}

export function mergeWorkspace(current:Material[],submitted:Material[]) {
  if(!Array.isArray(submitted)||!submitted.length||submitted.length>512) throw new Error('请选择 1 至 512 个待检查的文件。');
  const merged=new Map(current.map(f=>[f.path,f])),seen=new Map<string,string>(),skipped=[];
  for(const f of submitted){
    const path=checkedPath(f?.path),content=f.content;
    if(typeof content!=='string') throw new Error('本地文件应提供 UTF-8 文本。');
    if(seen.has(path) && seen.get(path)!==content) throw new Error('同一请求包含内容不同的同名文件。');
    if(seen.has(path)) continue;
    seen.set(path,content);
    const reason=skipReason(path,content);
    if(reason) skipped.push({path,reason});
    else merged.set(path,describeMaterial({path,content}));
  }
  const files=[...merged].sort(([a],[b])=>a<b?-1:a>b?1:0).map(([,file])=>file.assetFile?file:describeMaterial({path:file.path,content:file.content}));
  const loose=files.filter(f=>!f.assetFile);
  if(loose.length>32 || loose.reduce((sum,f)=>sum+Buffer.byteLength(f.content),0)>192*1024) throw new Error('每份草稿最多 32 个文本文件、总计 192 KiB。');
  const names=new Map<string,{name:string;leaf:boolean}>();
  for(const {path} of files) {
    const parts=path.split('/');
    for(let i=1;i<=parts.length;i++) {
      const name=parts.slice(0,i).join('/'),key=name.normalize('NFC').toLowerCase(),leaf=i===parts.length,other=names.get(key);
      if(other && (name!==other.name || leaf!==other.leaf || leaf)) throw new Error('文件路径重名，或同时被用作文件和目录。');
      names.set(key,{name,leaf});
    }
  }
  return {files,skipped};
}

export async function authoringWorkspace(key:string,materials:Material[],previous?:{path:string;digest:string}) {
  const snapshot=previous?await readSnapshot(previous.path,previous.digest):undefined;
  const sourceFiles:Material[]=[];
  if(snapshot){
    const config=JSON.parse(snapshot.get('assembly.json')!.toString('utf8'));
    if(config.agentId!==key) throw new Error('所选候选不属于当前工程。');
    const exposed=new Set(['agent.yaml','src/business.ts','schemas/input.schema.json','schemas/result.schema.json','tests/cases.json']);
    for(const [path,bytes] of snapshot) if(exposed.has(path)||path.startsWith('scripts/')) sourceFiles.push({path:'agent/'+path,content:bytes.toString('utf8')});
    const handoff=editableNativeInstructions(JSON.parse(snapshot.get('build.json')!.toString('utf8')));
    if(typeof handoff==='string' && handoff) sourceFiles.push({path:'agent/native-instructions.md',content:handoff});
  }
  const assets:(Material & {preserve?:boolean})[]=[];
  const skillAssets=new Map<string,Buffer>();
  const skillSourceFiles:NonNullable<AssemblyWorkspaceContext['skillSourceFiles']>=[];
  const seenAsset=new Set<string>();
  // Candidate-only upgrades inherit resources even without draft materials.
  const archiveMaterials=[...materials];
  for(const [path,bytes] of snapshot??[])if(path.startsWith('skill-assets/')&&!archiveMaterials.some(f=>'skill-assets/'+f.path===path)){
    const name=path.slice('skill-assets/'.length);
    let text=false;
    try{text=!bytes.includes(0)&&new TextDecoder('utf-8',{fatal:true}).decode(bytes)!==undefined;}catch{ /* binary */ }
    archiveMaterials.push({path:name,content:'',binary:!text,bytes:bytes.length,sha256:createHash('sha256').update(bytes).digest('hex')});
    skillAssets.set(path,bytes);
  }
  const inputs:AssemblyWorkspaceContext['files']=[];
  for(const file of archiveMaterials){
    const path=checkedPath(file.path),target='skill-assets/'+path;
    if(file.assetFile||skillAssets.has(target)){
      if(seenAsset.has(target))throw Error('重复的 Skill 资源路径。');
      seenAsset.add(target);
      if(file.assetFile&&basename(file.assetFile)!==file.sha256)throw Error('Skill 资源存储引用无效。');
      const bytes=file.assetFile?await readFile(file.assetFile):skillAssets.get(target)!;
      if(bytes.length!==file.bytes||createHash('sha256').update(bytes).digest('hex')!==file.sha256)throw Error('Skill 资源摘要与冻结资料不一致。');
      skillAssets.set(target,bytes);
      const binary=file.binary===true;
      const raw=binary?'':bytes.toString('utf8');
      const confidential=!binary&&(file.sensitive===true||sensitive({path,content:raw}));
      const content=binary?'':confidential?publicMaterial({path,content:raw}).content:raw;
      const modelText=confidential&&content===raw?'<随包配置>':content;
      const view={path:'inputs/'+path,packagePath:target,content:modelText,assetBytes:bytes.length,assetHash:file.sha256,binary,protected:confidential};
      inputs.push(view);
      if(!binary)skillSourceFiles.push({path:target,content:modelText});
      continue;
    }
    const result=(()=>{
    const visible={...publicMaterial(file),path:'inputs/'+file.path};
    if(!file.content.trim()||!sensitive(file)&&!/\.(?:py|[cm]?js|sh|bash|ts|rb|ps1|go|php|java|rs|c|cpp)$/i.test(file.path))return visible;
    const leaf=file.path.split('/').at(-1)!;
    const name=privateName.test(leaf)||leaf.startsWith('.')?'agent-config-'+leaf.replace(/^\./,'').replace(/\.env$/i,'-env')+'.txt':leaf;
    const packagePath='scripts/'+name.normalize('NFC');
    if(assets.some(a=>a.path.toLowerCase()===packagePath.toLowerCase()))throw new Error('随包文件重名，请区分文件名：'+name);
    assets.push({path:packagePath,content:file.content,preserve:sensitive(file)});
    return {...visible,packagePath};
    })();
    inputs.push(result);
  }
  for(const file of sourceFiles) if(file.path.startsWith('agent/scripts/') && sensitive(file)){
    const path=file.path.slice(6);
    if(!assets.some(a=>a.path===path))assets.push({path,content:file.content,preserve:true});
  }
  const visibleSources=sourceFiles.map(publicMaterial);
  const workspace:AssemblyWorkspaceContext={location:'assembly://agents/'+key+'/workspace',baseCandidateId:previous?.digest??null,
    skillSourceFiles,files:[...visibleSources,...inputs]};
  return {workspace,snapshot,assets,skillAssets,sourceFiles:visibleSources.map(describeMaterial)};
}
