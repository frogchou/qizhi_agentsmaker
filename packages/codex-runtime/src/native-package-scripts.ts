import { extname } from 'node:path';
import { workOrderCapabilities } from '../../agent-protocol/src/work-order-capabilities.js';
export const canRunPackageScript = (path:string) => (workOrderCapabilities.packageScript.extensions as readonly string[]).includes(extname(path).toLowerCase());
