import assert from 'node:assert/strict'
import {spawn} from 'node:child_process'
import {createHash} from 'node:crypto'
import {createRequire} from 'node:module'
import fs from 'node:fs/promises'
import path from 'node:path'
import {pathToFileURL} from 'node:url'
const project=process.cwd(),run=path.resolve('.runtime/v03-p-dec09')
const modules=process.env.P03_BROWSER_MODULES || path.resolve(process.env.USERPROFILE,'.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules')
const {chromium}=createRequire(import.meta.url)(path.join(modules,'playwright'))
const edge='C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe'
const browser=await chromium.launch({executablePath:edge,headless:true})
const page=await browser.newPage({viewport:{width:1150,height:780}})
const read=async file=>JSON.parse(await fs.readFile(file,'utf8'))
const write=(name,value)=>fs.writeFile(path.join(run,name),JSON.stringify(value,null,2))
try {
if(process.argv[2]==='web'){
  const launcher=path.join(run,'launcher')
  const session=(await read(path.join(run,'seeds/orders/seed.json')))[0]
  const baseline=await read(path.join(run,'replay-v2/group/receipt.json'))
  const stop=path.join(run,'web-stop')
  await fs.rm(stop,{force:true})
  const profile=(await read(path.join(launcher,'profile.json'))).profile
  const env={...process.env,P03_RUN:run,PYTHONUTF8:'1',APPDATA:path.join(launcher,profile),PYTHONPATH:[path.join(launcher,'hooks'),path.join(project,'src'),path.join(project,'.venv/Lib/site-packages')].join(';'),Path:path.join(process.env.SystemRoot,'System32')}
  delete env.PATH
  env.Path=path.join(process.env.SystemRoot,'System32')
  const proc=spawn(process.env.ComSpec,['/d','/c','start.bat','--port','0'],{cwd:launcher,env,windowsHide:true})
  try{
    const addr=await new Promise((resolve,reject)=>{
      let buf='';const timer=setTimeout(()=>reject(Error('entry timeout')),20000)
      proc.stderr.on('data',d=>process.stderr.write(d))
      proc.stdout.on('data',d=>{buf+=d.toString();const m=buf.match(/http:\/\/127\.0\.0\.1:\d+\/#entry=[A-Za-z0-9_-]+(?=[^\w-])/);if(m){clearTimeout(timer);resolve(m[0])}})
      proc.once('exit',code=>{clearTimeout(timer);reject(Error('launcher exit '+code))})
    })
    const url=new URL(addr);url.searchParams.set('session',session)
    const res=await page.goto(url.toString());assert.equal(res.status(),200)
    await page.getByText('已进入',{exact:true}).waitFor()
    assert(!page.url().includes('entry='))
    await page.getByRole('button',{name:'来源',exact:true}).click()
    await page.waitForFunction(()=>document.querySelector('pre')?.textContent.includes('orders'))
    await page.getByRole('button',{name:'分析',exact:true}).click()
    await page.reload();await page.getByText(session,{exact:true}).waitFor()
    await page.getByRole('button',{name:'结果',exact:true}).click()
    await page.getByRole('button',{name:'下载 CSV'}).waitFor()
    const [download]=await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:'下载 CSV'}).click()])
    const digest=createHash('sha256').update(await fs.readFile(await download.path())).digest('hex')
    assert.equal(digest,baseline.answer.product_views[0].files[0].sha256)
    const deny=await page.request.get(url.origin+'/api/settings')
    assert.equal(deny.status(),403)
    const filePath='/api/sessions/'+session+'/results/'+encodeURIComponent(baseline.answer.product_views[0].ref)+'/files/csv?answer_id='+baseline.answer.answer_id
    const fileDeny=await page.request.get(url.origin+filePath)
    assert.equal(fileDeny.status(),403)
    const appHeaders={'X-Kratos-Access':await page.evaluate(()=>sessionStorage.getItem('access'))}
    const revoke=await page.request.post(url.origin+'/api/sessions/'+session+'/sources/'+encodeURIComponent('source:orders:v1')+'/revoke',{headers:{...appHeaders,Origin:url.origin},data:{}})
    assert.equal(revoke.status(),200)
    const revoked=await page.request.get(url.origin+filePath,{headers:appHeaders})
    assert([403,404,409].includes(revoked.status()))
    await page.screenshot({path:path.join(run,'web.png')})
    await write('web.json',{browser:browser.version(),node_on_server_path:false,launcher:'signed start.bat; browser opener captured for test',session,answer:baseline.answer.answer_id,source_tab:true,refresh:true,asset_count:await page.locator('script[src]').count(),download_sha256:digest,unauthorized_status:deny.status(),file_no_access:fileDeny.status(),file_after_revoke:revoked.status()})
  }finally{await fs.writeFile(stop,'done')}
}else{
  const dir=path.join(run,'report'),outputs=path.resolve('docs/design/evidence/v0.3-preflight/sample')
  await fs.mkdir(outputs,{recursive:true})
  const content=await read(path.join(dir,'content.json'))
  const uri=f=>pathToFileURL(f).href
  await page.goto(uri(path.join(dir,'chart.html')))
  await page.locator('.main-svg').first().waitFor()
  const fig=await page.evaluate(async()=>{const g=document.querySelector('.js-plotly-plot');return {image:await Plotly.toImage(g,{format:'png',width:1024,height:370}),points:Array.from(g.data[0].y)}})
  assert.equal(fig.points.length,60)
  const esc=x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;')
  const body=content.body.replace(/\[\[p\d+\]\]/g,'')
  const table=content.rows.map((row,i)=>'<tr>'+row.map(x=>i?'<td>'+esc(x)+'</td>':'<th>'+esc(x)+'</th>').join('')+'</tr>')
  const style='@page{size:A4 landscape;margin:12mm}body{font:14px "Microsoft YaHei",sans-serif;color:#133331}h1{font-size:22px}img{max-width:100%;height:210px}table{border-collapse:collapse;width:100%;font-size:11px}td,th{padding:4px;text-align:right;border:1px solid #a4b5ad}thead{display:table-header-group}tr,figure{break-inside:avoid}'
  const html='<!doctype html><html lang="zh-CN"><meta charset="utf-8"><title>日收入样件</title><style>'+style+'</style><h1>日收入 · Daily revenue</h1><p>'+esc(body)+'</p><figure><img src="'+fig.image+'"><figcaption>日收入 Daily revenue（元） · 60 日合成样本</figcaption></figure><table><thead>'+table[0]+'</thead><tbody>'+table.slice(1).join('')+'</tbody></table></html>'
  const markdown='# 日收入 · Daily revenue\n\n'+body+'\n\n![日收入 Daily revenue（元）](images/trend.png)\n\n日收入 Daily revenue（元） · 60 日合成样本\n\n'+[content.rows[0],content.rows[0].map(()=>'---'),...content.rows.slice(1)].map(r=>'| '+r.join(' | ')+' |').join('\n')+'\n'
  const mdDir=path.join(dir,'markdown');await fs.mkdir(path.join(mdDir,'images'),{recursive:true})
  await fs.writeFile(path.join(mdDir,'images/trend.png'),Buffer.from(fig.image.split(',')[1],'base64'))
  await fs.writeFile(path.join(mdDir,'report.md'),markdown)
  await fs.writeFile(path.join(outputs,'report.html'),html)
  await page.context().setOffline(true)
  await page.goto(uri(path.join(outputs,'report.html')))
  assert.equal(await page.locator('tbody tr').count(),60)
  await page.pdf({path:path.join(outputs,'report.pdf'),preferCSSPageSize:true,printBackground:true})
  const {marked}=await import(uri(path.join(modules,'marked/lib/marked.esm.js')))
  await fs.writeFile(path.join(mdDir,'preview.html'),'<meta charset="utf-8">'+marked.parse(await fs.readFile(path.join(mdDir,'report.md'),'utf8')))
  await page.goto(uri(path.join(mdDir,'preview.html')))
  assert.equal(await page.locator('tbody tr').count(),60)
  assert(await page.locator('img').evaluate(el=>el.complete&&el.naturalWidth>0))
  await write('render.json',{answer:content.answer_id,products:content.products,rows:60,columns:10,chart_points:fig.points.length,edge:browser.version(),markdown_renderer:'marked',offline_html_and_md:true})
}
}finally{await browser.close()}
