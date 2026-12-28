import {createRequire} from 'node:module';
import assert from 'node:assert/strict';
import {mkdir} from 'node:fs/promises';
import {renderInteraction} from '../src/interaction-ui.js';
import {sshNodePanel} from '../src/ssh-node-ui.js';
const require=createRequire(import.meta.url);
const {chromium}=require(process.env.CONEALE_PLAYWRIGHT);
const {html}=renderInteraction({title:'Coneale nodes',csrf:'local-fixture-only',body:sshNodePanel({ssh_nodes:[{target:'fixture-node',label:'Fixture CPU node',health:'unverified',policy:'read_only',enabled:false,allowed_client_ids:['fixture-client']}]},{devices:[{target:'fixture-node',host:'192.0.2.1'}]})});
const browser=await chromium.launch({executablePath:process.env.CONEALE_CHROME||'/usr/bin/google-chrome',headless:true});
try{
 await mkdir('/tmp/coneale-review13-evidence',{recursive:true});
 for(const width of [390,768,1280]){
  const page=await browser.newPage({viewport:{width,height:900}});
  await page.setContent(html);
  assert.equal(await page.getByRole('heading',{name:'SSH devices',exact:true}).count(),1);
  await page.getByText('Register an existing SSH device',{exact:true}).click();
  const form=page.locator('form').last();
  await form.getByLabel('Display name').fill('Verified fixture');
  await form.getByRole('combobox',{name:/Access policy/}).selectOption('operator');
  await form.getByLabel('Authorized client IDs (one per line)').fill('fixture-client');
  const fields=await form.evaluate(f=>Object.fromEntries(new FormData(f)));
  assert.equal(fields.label,'Verified fixture');assert.equal(fields.target,'fixture-node');assert.equal(fields.policy,'operator');
  assert.equal(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),true);
  await page.screenshot({path:`/tmp/coneale-review13-evidence/ssh-owner-${width}.png`,fullPage:true});
  await page.emulateMedia({reducedMotion:'reduce'});
  assert.equal(await page.locator('button').first().evaluate(e=>getComputedStyle(e).transitionDuration),'0s');
  await page.close();
  console.log('Actual browser layout/form fixture passed:',width);
 }
}finally{await browser.close();}
