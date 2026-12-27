import {createRequire} from 'node:module';
import {readFile,mkdir} from 'node:fs/promises';
import assert from 'node:assert/strict';
import {renderInteraction} from '../src/interaction-ui.js';
import {renderGatewaySettings} from '../src/gateway-settings.js';
const require=createRequire(import.meta.url);
const {chromium}=require(process.env.CONEALE_PLAYWRIGHT);
const dir=process.env.CONEALE_EVIDENCE||'/tmp/coneale-unified-gateway-ui';await mkdir(dir,{recursive:true});
const browser=await chromium.launch({executablePath:'/usr/bin/google-chrome-stable',headless:true,args:['--no-sandbox']});
try{
 for(const width of [390,768,1280]){
  const page=await browser.newPage({viewport:{width,height:900}});
  const html=renderInteraction({title:'Coneale Gateway',subtitle:'Settings',csrf:'fixture',body:renderGatewaySettings(null)}).html;
  await page.setContent(html);assert(await page.getByRole('heading',{name:'Coneale Gateway',exact:true}).count());
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  await page.screenshot({path:`${dir}/settings-${width}.png`,fullPage:true});
  await page.getByRole('button',{name:'Switch to dark theme'}).click();
  await page.screenshot({path:`${dir}/settings-${width}-dark.png`,fullPage:true});await page.close();
 }
 const page=await browser.newPage({viewport:{width:1280,height:900}});
 let html=await readFile(new URL('../../../../apps/coneale-showcase/index.html',import.meta.url),'utf8');
 const css=await readFile(new URL('../../../../apps/coneale-showcase/showcase.css',import.meta.url),'utf8');
 html=html.replace('<link rel="stylesheet" href="./showcase.css">','<style>'+css+'</style>');
 await page.setContent(html);
 assert.equal(await page.getByRole('link',{name:'Open Coneale',exact:true}).getAttribute('href'),'https://ai.bchbenjamin.in/');
 await page.screenshot({path:dir+'/landing.png',fullPage:true});
 await page.close();console.log('Gateway Settings and landing source fixtures visually captured at',dir);
}finally{await browser.close();}
