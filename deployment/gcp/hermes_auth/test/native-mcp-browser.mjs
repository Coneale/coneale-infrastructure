import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {renderInteraction} from '../src/interaction-ui.js';
import {renderNative,nativeForm} from '../src/native-mcp-admin.js';
const require=createRequire(import.meta.url);
const {chromium}=require(process.env.CONEALE_PLAYWRIGHT);
const data={connections:[{name:'demo',url:'https://example.com/mcp',auth:'oauth',enabled:false,tools:[],writes:[]}],flow:{status:'authorization_required',name:'demo',authorization_url:'https://example.com/authorize?state=fixture'}};
const preview={name:'demo',tools:[{name:'search',description:'Find records',read_only:true},{name:'send',description:'Send a record',read_only:false}]};
const {html}=renderInteraction({title:'Coneale administration',body:'<nav aria-label="Administration">Native MCP</nav>'+renderNative(data,preview),csrf:'fixture'});
const browser=await chromium.launch({executablePath:process.env.CONEALE_CHROME||'/usr/bin/google-chrome',headless:true,args:['--no-sandbox']});
try{
 for(const width of [390,1280]){
  const page=await browser.newPage({viewport:{width,height:800}});
  await page.setContent(html);
  assert.equal(await page.getByRole('heading',{name:'Native Hermes connectors'}).count(),1);
  await page.getByLabel('MCP server URL').fill('https://another.example/mcp');
  assert.equal(await page.getByLabel('Connection name (optional)').isVisible(),false);
  assert.equal(await page.locator('#native-auth').inputValue(),'oauth');
  await page.getByText('Advanced options · manual credentials',{exact:true}).click();
  await page.getByLabel('Authentication',{exact:true}).selectOption('header');
  await page.getByLabel('Bearer credential (only for manual authentication)').fill('fixture-token');
  assert.equal(await page.getByRole('button',{name:'Connect',exact:true}).isVisible(),true);
  await page.locator('[name="read:search"]').check();
  await page.locator('[name="write:send"]').check();
  await page.locator('[name="write_ack"]').check();
  const data=await page.locator('form').filter({has:page.locator('[name="write_ack"]')}).evaluate(f=>Object.fromEntries(new FormData(f)));
  assert.deepEqual(nativeForm({...data,operation:'native-select'}),{operation:'select',name:'demo',reads:['search'],writes:['send'],write_ack:true});
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  assert.equal(await page.getByRole('link',{name:'Authorize with provider'}).getAttribute('href'),'https://example.com/authorize?state=fixture');
  await mkdir('browser-evidence',{recursive:true});
  await page.screenshot({path:'browser-evidence/native-mcp-'+width+'.png',fullPage:true});
  await page.emulateMedia({reducedMotion:'reduce'});
  assert.equal(await page.locator('#native-connectors').evaluate(e=>getComputedStyle(e).animationName),'none');
  assert.equal(await page.locator('button.primary').first().evaluate(e=>getComputedStyle(e).transitionDuration),'0s');
  await page.close();
  console.log('Browser form and viewport verified:',width);
 }
}finally{await browser.close();}
