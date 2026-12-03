import { pngDimensions } from '../../codex-runtime/src/png.js';
import { renderNativeImage } from './image-export.js';
import type { Action, ImageRender } from './sdk.js';
export const nativeImageSkill='codex.imagegen';
export function nativeDeliveryProblem(action:Extract<Action,{kind:'finish'}>,required:boolean,granted:boolean,nativeSession=false) {
  if(nativeSession) {
    if(!action.delivery?.items.length&&!action.artifacts?.length&&!action.runtimeArtifacts?.length&&!Object.entries(action.output).some(([key,value])=>
      key!=='assemblyVerification'&&value!=null&&(typeof value!=='string'||value.trim().length>0)))
      return '本轮原生会话已完成，程序未交回可核验的业务结果或文件。';
    return;
  }
  if (required && !action.runtimeArtifacts?.length) return '此版本要求原生生图，当前交付缺少来自本次工具回执的 PNG。';
  if (action.runtimeArtifacts?.length && !granted) return '当前节点没有导出原生图像的授权。';
}
export async function nativeExportBytes(source:Buffer,render?:ImageRender,signal?:AbortSignal) {
  signal?.throwIfAborted();
  if (!render) return source;
  const png=await renderNativeImage(source,render,signal);
  const {w,h}=pngDimensions(png,'export');
  if (w!==render.width || h!==render.height) throw new Error(`导出的 PNG 实际尺寸为 ${w}×${h}，排版要求 ${render.width}×${render.height}。`);
  return png;
}
