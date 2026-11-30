import {copyFile,readFile} from 'node:fs/promises';
for(const name of ['monitor.css','monitor.js']) await copyFile(new URL('../../monitor_web/'+name,import.meta.url),new URL('../dist/'+name,import.meta.url));
const html=await readFile(new URL('../dist/index.html',import.meta.url),'utf8');
for(const id of ['vista-folios','vista-logs','analitica-dispositivos','monitor.js','monitor.css']) if(!html.includes(id)) throw Error('Build incompleto: '+id);
