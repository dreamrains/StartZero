// Six browser turns, one at a time. Persist timings without instance access credentials.
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import {spawn} from 'node:child_process'
import {once} from 'node:events'
import {createInterface} from 'node:readline'
import {createRequire} from 'node:module'
const modules=path.resolve(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules')
const {chromium}=createRequire(import.meta.url)(path.join(modules,'playwright'))
const browser=await chromium.launch({executablePath:'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',headless:true})
const matched=process.argv[2]==='matched'
const root=path.resolve('.runtime/v03-p-dec09',matched?'matched/web':'latency-web')
try {
  const indices=matched?[Number(process.argv[3])]:process.argv[2]==='consult'?[6,7]:[0,1,2,3,4,5]
  for(const index of indices){
    const child=spawn(path.resolve('.venv/Scripts/python.exe'),['docs/design/evidence/v0.3-preflight/latency_server.py',String(index),...(matched?['matched']:[])],{windowsHide:true,env:{...process.env,PYTHONUTF8:'1'}})
    child.stderr.pipe(process.stderr)
    const done=once(child,'exit')
    const output=createInterface({input:child.stdout})
    const context=await browser.newContext()
    let requestId=''
    try{
      const line=await Promise.race([once(output,'line').then(([line])=>line),done.then(()=>{throw Error('server stopped during setup')})])
      const boot=JSON.parse(line)
      const page=await context.newPage()
      await page.addInitScript(s=>localStorage.setItem('kratos.session',s),boot.session)
      await page.goto(boot.url)
      await page.waitForFunction(s=>document.querySelector('#session-id')?.textContent.includes(s),boot.session)
      await page.locator('#question').fill(boot.question)
      await page.evaluate(()=>{
        window.timings={}
        document.querySelector('#send').addEventListener('click',()=>{window.timings.click=performance.now()},{once:true,capture:true})
        const observer=new MutationObserver(()=>{
          const t=window.timings
          if(t.click===undefined)return
          const mark=k=>{if(t[k]===undefined)t[k]=performance.now()-t.click}
          if(document.querySelector('.turn .stage'))mark('acceptedProgressMs')
          if(document.querySelector('.turn [data-stage="computed"]'))mark('computedProgressMs')
          if(document.querySelector('.turn[data-answer] .body')?.innerText.trim())mark('answerDomMs')
          if(document.querySelector('.confirmation'))mark('confirmationMs')
        })
        observer.observe(document.querySelector('#turns'),{childList:true,subtree:true,attributes:true})
      })
      const ack=page.waitForResponse(r=>r.request().method()==='POST' && new URL(r.url()).pathname.endsWith('/requests'))
      await page.locator('#send').click()
      const response=await ack
      assert(response.ok())
      requestId=(await response.json()).request_id
      assert(requestId)
      await page.waitForFunction(()=>document.querySelector('.turn[data-answer] .body')?.innerText.trim()||document.querySelector('.confirmation')||document.querySelector('.turn .error'),{},{timeout:325000})
      const timing=await page.evaluate(()=>({...window.timings,click:undefined,answer:document.querySelector('.turn[data-answer]')?.dataset.answer,visible:document.querySelector('.turn .body')?.innerText.slice(0,220)}))
      await fs.writeFile(path.join(root,boot.name,'browser.json'),JSON.stringify({browser:browser.version(),request:requestId,...timing},null,2))
      console.log(boot.name,timing.acceptedProgressMs,timing.answerDomMs,timing.answer)
    } finally{
      child.stdin.end(requestId+'\n')
      const [code]=await done
      await context.close()
      assert.equal(code,0)
    }
    const names=await fs.readdir(root)
    const name=names.find(n=>n.startsWith((index+1)+'-'))
    const server=JSON.parse(await fs.readFile(path.join(root,name,'server.json'),'utf8'))
    if(server.calls.some(c=>['rate_limited','network','unauthorized'].includes(c.termination))||!server.calls.some(c=>c.usage))throw Error('Provider failed; stop batch')
  }
}finally{await browser.close()}
