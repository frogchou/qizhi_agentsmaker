import {Type,type Static} from '@sinclair/typebox';
import {mkdir,writeFile} from 'node:fs/promises';
import {dirname,join} from 'node:path';
import type {AssemblyWorkspaceContext} from './draft-workspace-context.js';

export const SkillEdits=Type.Array(Type.Object({
  path:Type.String({maxLength:530}),before:Type.String({minLength:1,maxLength:16384}),after:Type.String({maxLength:16384})
},{additionalProperties:false}),{maxItems:64});
export async function materializeModelTexts(root:string,files:AssemblyWorkspaceContext['skillSourceFiles']){
  for(const {path,content} of files??[]){
    if(!path.startsWith('skill-assets/')||path.includes('\\')||path.includes(':')||path.split('/').some(p=>!p||p==='.'||p==='..'))throw Error('无效的 Skill 资源路径。');
    const dest=join(root,path);
    await mkdir(dirname(dest),{recursive:true,mode:0o700});
    await writeFile(dest,content,{mode:0o400,flag:'wx'});
  }
}
export function applySkillEdits(base:ReadonlyMap<string,Buffer>, edits:Static<typeof SkillEdits>,workspace?:Pick<AssemblyWorkspaceContext,'files'>){
  const result=new Map(base);
  const changes=new Map<string,{start:number;end:number;after:string}[]>();
  for(const {path,before,after} of edits){
    const view=workspace?.files.find(f=>f.packagePath===path);
    const bytes=base.get(path);
    if(!bytes||!view||view.binary||view.protected||!path.startsWith('skill-assets/')||!bytes.equals(Buffer.from(view.content)))
      throw Error('只可适配已提供且未脱敏的 Skill 文本。');
    const start=view.content.indexOf(before),end=start+before.length;
    if(!before.trim()||before===after||start<0||view.content.indexOf(before,start+1)!==-1||before.trim()===view.content.trim())
      throw Error('Skill 修改必须唯一定位原文件的一处局部内容。需要完整替换入口时请另写适配脚本。');
    const spans=changes.get(path)??[];
    if(spans.some(s=>s.start<end&&start<s.end))throw Error('Skill 修改片段不能重叠。');
    spans.push({start,end,after});changes.set(path,spans);
  }
  for(const [path,spans] of changes){
    let text=base.get(path)!.toString('utf8');
    for(const {start,end,after} of spans.sort((a,b)=>b.start-a.start))text=text.slice(0,start)+after+text.slice(end);
    result.set(path,Buffer.from(text));
  }
  return result;
}
