'use client'
import {useEffect,useState} from 'react'

export default function Page(){
  const [session,setSession]=useState(''),[message,setMessage]=useState('正在进入'),[tab,setTab]=useState('来源')
  const [value,setValue]=useState(''),[answer,setAnswer]=useState<any>(null)
  const api=(path:string)=>fetch(path,{headers:{'X-Kratos-Access':sessionStorage.getItem('access')||''},cache:'no-store'})
  useEffect(()=>{async function enter(){
    const params=new URL(location.href)
    const entry=new URLSearchParams(params.hash.slice(1)).get('entry')
    if(entry){
      const response=await fetch('/api/access/exchange',{method:'POST',body:JSON.stringify({entry})})
      history.replaceState(null,'',params.pathname+params.search)
      if(!response.ok) throw Error('请重新进入')
      sessionStorage.setItem('access',(await response.json()).access)
    }
    if(!(await api('/api/settings')).ok)throw Error('请重新进入')
    const id=params.searchParams.get('session')||sessionStorage.getItem('session')||''
    sessionStorage.setItem('session',id);setSession(id);setMessage('已进入')
  }enter().catch(e=>setMessage(e.message))},[])
  async function show(name:string){
    setTab(name);setValue('');setAnswer(null)
    const path='/api/sessions/'+session+(name==='来源'?'/sources':name==='分析'?'/requests':'/answers')
    const res=await api(path)
    if(!res.ok){setValue('读取失败 '+res.status);return}
    const data=await res.json()
    if(name==='结果'&&data.length){
      const detail=await api('/api/sessions/'+session+'/answers/'+data[0].answer_id)
      setAnswer(await detail.json())
    }else setValue(JSON.stringify(data))
  }
  async function download(){
    const item=answer.product_views[0], res=await api('/api/sessions/'+session+'/results/'+encodeURIComponent(item.ref)+'/files/csv?answer_id='+answer.answer_id)
    if(!res.ok){setValue('文件不可用 '+res.status);return}
    const url=URL.createObjectURL(await res.blob()),a=document.createElement('a')
    a.href=url;a.download='groups.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  return <main><h1>分析会话</h1><p role="status">{message}</p><small>{session}</small>
    <nav>{['来源','分析','结果'].map(name=><button key={name} onClick={()=>show(name)}>{name}</button>)}</nav>
    <h2>{tab}</h2><pre>{value}</pre>{answer&&<section><p>{answer.body}</p><button onClick={download}>下载 CSV</button></section>}
  </main>
}
