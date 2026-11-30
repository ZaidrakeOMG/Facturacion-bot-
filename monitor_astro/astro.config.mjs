import {defineConfig} from 'astro/config';
export default defineConfig({output:'static',publicDir:false,build:{format:'file'},compressHTML:true,telemetry:false});
