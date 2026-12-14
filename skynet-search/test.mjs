import test from 'node:test'
import assert from 'node:assert/strict'
import {execFileSync} from 'node:child_process'
import {IncomingMessage,ServerResponse} from 'node:http'
import {Duplex} from 'node:stream'

test('API + MCP + worker', {timeout:90000}, async t=>{
 const a='a'.repeat(40), b='b'.repeat(40), w='w'.repeat(40)
 Object.assign(process.env,{NODE_ENV:'test',DB_PATH:':memory:',APP_TOKENS:JSON.stringify({a,b}),WORKER_TOKEN:w})
 const {default:api}=await import('./server.mjs')
 async function call(key,path,data,expected=200){
   const socket=new Duplex({read(){},write(chunk,enc,cb){cb()}})
   const req=new IncomingMessage(socket)
   req.url=path
   req.complete=true
   req.method=data?'POST':'GET'
   const body=JSON.stringify(data||{})
   req.headers={host:'localhost',authorization:'Bearer '+key,'content-type':'application/json',accept:'application/json, text/event-stream','content-length':String(Buffer.byteLength(body))}
   req.rawHeaders=Object.entries(req.headers).flat()
   req.push(Buffer.from(body))
   req.push(null)
   const res=new ServerResponse(req)
   res.assignSocket(socket)
   const parts=[]
   for(const method of ['write','end']){
     const original=res[method]
     res[method]=function(chunk,...args){
       if(chunk) parts.push(Buffer.from(chunk))
       return original.call(this,chunk,...args)
     }
   }
   await new Promise(resolve=>{res.once('finish',resolve);api(req,res)})
   const text=Buffer.concat(parts).toString()
   assert.equal(res.statusCode,expected,path+' '+text)
   if(expected===200||expected===202) return JSON.parse(text)
 }
 const rpc=(name,args)=>call(a,'/mcp',{jsonrpc:'2.0',id:1,method:'tools/call',params:{name,arguments:args}}).then(r=>JSON.parse(r.result.content[0].text))
 const data={marca:'HP',variaciones:['1010']}
 await call(a,'/worker/claim',{},401)
 await call(w,'/v1/jobs',{},401)
 await call(a,'/v1/jobs',{},400)
 const {id}=await rpc('verificar_impresora',data)
 assert.equal((await call(a,'/v1/jobs',{tipo:'impresora',...data},202)).id,id)
 await call(b,'/v1/jobs/'+id,null,404)
 const job=await call(w,'/worker/claim',{})
 assert.equal(job.id,id)
 await call(w,'/worker/claim',{},204)
 await call(w,'/worker/'+id+'/finish',{lease:id,error:'empty'},409)
 await call(w,'/worker/'+id+'/heartbeat',{lease:job.lease})
 const py=`import json,worker,sys
worker.search=lambda q:[dict(titulo='HP LaserJet-1010',texto='',url='https://example.org')]
worker.model=lambda d,r:dict(candidatos=['LaserJet 1010','Otro'])
worker.post=lambda path,**data: print(json.dumps([path,data]))
worker.run(json.loads(sys.argv[1]))`
 const [path,body]=JSON.parse(execFileSync('python3',['-c',py,JSON.stringify(job)]))
 await call(w,'/worker/'+path,body)
 const row=await rpc('consultar_busqueda',{id})
 assert.equal(row.state,'done')
 assert.deepEqual(row.result.candidatos.map(x=>x.en_google),[true,false])
 assert.deepEqual(await call(a,'/v1/jobs/'+id),row)
 await call(w,'/worker/'+id+'/finish',{lease:job.lease,error:'empty'},409)
})
