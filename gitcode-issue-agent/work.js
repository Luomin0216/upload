'use strict';
const $=s=>document.querySelector(s),root=$('#root'),esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const paths={logo:'M4 17 12 4h8L9 21M7 12h11',home:'M3 10 12 3l9 7v11h-6v-8H9v8H3Z',tasks:'M9 6h12M9 12h12M9 18h12M2 5l2 2 2-3M2 11l2 2 2-3M2 17l2 2 2-3',approve:'M12 2 3 6v6q2 8 9 10 7-2 9-10V6ZM8 12l3 3 5-6',agent:'M4 7h16v13H4ZM12 3v4M9 12v2m6-2v2M2 11v5m20-5v5',skills:'M12 2 2 8l10 6 10-6ZM2 12l10 6 10-6M2 16l10 6 10-6',repo:'M5 3h14v18H5q-2 0-2-2V5q0-2 2-2ZM3 18h16M8 7h6',plus:'M12 4v16M4 12h16',send:'M12 20V4m-7 7 7-7 7 7',arrow:'M9 6l6 6-6 6',chat:'M3 4h18v13H9l-6 4Z',code:'m7 6-6 6 6 6m10-12 6 6-6 6M14 4l-4 16',logout:'M10 3H3v18h7m-1-9h12m-5-5 5 5-5 5',menu:'M3 6h18M3 12h18M3 18h18',bug:'M6 10h12v5a6 6 0 0 1-12 0ZM8 10V7a4 4 0 0 1 8 0v3M2 8l4 4m12 0 4-4M2 15h4m12 0h4M12 15v6'};
const icon=n=>'<svg aria-hidden="true" viewBox="0 0 24 24"><path d="'+paths[n]+'"/></svg>',mark='<span class="mark">'+icon('logo')+'</span>';
const names={home:'工作台',tasks:'全部任务',approve:'待审批',agent:'Agent',skills:'Skills',repo:'项目空间'},labels={queued:'排队中',running:'执行中',failed:'执行失败',analyzing:'分析中',needs_info:'待补充',answered:'已解答',waiting_approval:'待审批',fixing:'修复中',publishing:'待核对发布',waiting_merge:'待合入',done:'已合入'},modes={consult:'项目咨询',plan:'修复方案',fix:'代码修复'};
const local=t=>t.issue.startsWith('w-'),title=t=>esc(t.title||'Issue #'+t.issue),busy=t=>['queued','running','analyzing','fixing'].includes(t.state),status=t=>'<span class="pill '+(busy(t)?'blue':t.state==='failed'?'red':['done','answered'].includes(t.state)?'green':'orange')+'">'+esc(labels[t.state]||t.state)+'</span>';
let key=sessionStorage.getItem('wb')||'',data,page='home',filter='all',query='',detail,seq=0,timer,loading=false;
function toast(s){$('#toast').textContent=s;$('#toast').hidden=false;clearTimeout(timer);timer=setTimeout(()=>$('#toast').hidden=true,4500)}
async function api(url,body){
const r=await fetch('/workbench/api/'+url,{headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},method:body?'POST':'GET',body:body?JSON.stringify(body):undefined});
if(!r.ok){const x=await r.json().catch(()=>({}));if([401,403,503].includes(r.status)&&!body)login();throw Error(typeof x.detail==='string'?x.detail:'请求失败，请检查输入和网关状态')}return r.json()}
function login(){$('#repair')?.close();$('#skillDialog')?.close();seq++;key='';sessionStorage.removeItem('wb');data=null;page='home';$('#confirm').close();root.innerHTML='<form id="login" class="login panel"><div class="brand">'+mark+'Forge</div><h1>登录 AI 研发工作台</h1><p>使用服务器为你生成的工作台密钥。</p><input aria-label="工作台密钥" required type="password" autocomplete="current-password" placeholder="输入工作台密钥"><button class="primary">进入工作台</button></form>'}
const nav=(n,label,extra='')=>'<button data-go="'+n+'" class="'+(page===n?'active ':'')+extra+'">'+icon(n in paths?n:'plus')+label+'</button>';
function row(t){return '<button class="task" data-go="'+esc(t.issue)+'"><span class="tile">'+icon(local(t)?'chat':'repo')+'</span><div class="ellipsis"><b class="ellipsis">'+title(t)+'</b><small>'+(local(t)?'工作台 · 私人咨询':'GitCode #'+esc(t.issue))+(t.updated?' · '+new Date(t.updated*1000).toLocaleString('zh-CN',{month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}):'')+'</small></div>'+status(t)+icon('arrow')+'</button>'}
function list(){
let ts=visibleTasks().filter(t=>page==='approve'?t.state==='waiting_approval':page==='home'||((filter==='all'||(filter==='busy'?busy(t):filter==='git'?!local(t):filter==='local'?local(t):t.state===filter))&&((t.title||'')+' '+t.issue).toLowerCase().includes(query.toLowerCase())));
if(page==='home')ts=ts.slice(0,5);
return ts.map(row).join('')||'<div class="empty">'+(page==='home'?'发起第一条咨询，或等待 GitCode 事件进入工作台。':page==='approve'?'暂无待审批方案':'没有匹配的任务')+'</div>'}
function visibleTasks(){
 const linked=new Set(data.tasks.map(t=>t.chat).filter(Boolean));
 return data.tasks.filter(t=>!linked.has(t.issue)).map(t=>{
  const chat=t.chat&&data.tasks.find(x=>x.issue===t.chat);
  return chat?{...t,updated:Math.max(chat.updated,t.updated)}:t;
 }).sort((a,b)=>b.updated-a.updated);
}
function compose(t){return '<form id="compose" class="composer"><textarea aria-label="任务描述" required maxlength="3500" placeholder="'+(t?'私下追问、讨论方案或分析 PR…':'例如，列出未解决的 Issue，查一下哪些已有 PR，哪些还需要处理…')+'"></textarea><footer>'+(t?'':'<select aria-label="任务类型" id="mode"><option value="ask">私聊</option><option value="issue">指定 Issue 私聊</option><option value="plan">制定修复方案</option></select><input id="issue" type="number" min="1" placeholder="Issue 编号" aria-label="Issue 编号" hidden>')+'<span class="spacer"></span>'+icon('agent')+' OpenHands <button class="primary send" title="发送任务" aria-label="发送任务">'+icon('send')+'</button></footer></form><div class="hint" id="hint">'+(t?'仅在工作台回答。调整方案或公开补充请使用任务卡上的按钮。':'输入 #编号 可读取当前项目的 Issue 和评论，回答仅在工作台可见。')+'</div>'}
const prose=s=>esc(s).split('```').map((part,i)=>i%2?'<pre>'+part+'</pre>':part.replace(/^#{1,5} (.*)$/gm,'<b>$1</b>').replace(/\*\*([^*\n]+)\*\*/g,'<b>$1</b>').replace(/`([^`\n]+)`/g,'<code>$1</code>')).join('');
function progress(source=detail){
const phase={authorization_passed:'通过身份校验',read_issue:'读取 Issue',read_comments:'读取讨论记录',analyzing:'开始分析',skills_selected:'已选择技能',clone_repository:'拉取仓库',repository_ready:'仓库已就绪',agent_running:'启动 Agent',container_start:'沙箱开始运行',container_exit:'沙箱退出',agent_result_ready:'已生成结果',push_blocked:'阻止推送',push_branch:'推送分支',branch_pushed:'分支已推送',create_pr:'创建 PR',write_comment:'回写评论',comment_written:'已回写评论'};
const rows=source.phases.filter(p=>phase[p.phase]);
return rows.length?'<details class="panel"><summary>执行记录 · <b>'+phase[rows.at(-1).phase]+'</b></summary>'+rows.map(p=>'<p><time>'+new Date(p.created*1000).toLocaleTimeString()+'</time>　'+phase[p.phase]+'</p>').join('')+'</details>':'';
}
function installIntent(text){
 const links=text.match(/https?:\/\/[^\s<>，。！？、）)\x60]+/gi)||[];
 if(!/^\s*\/skill\s+install\b/i.test(text)&&!(/安装|install\b/i.test(text)&&(/skill/i.test(text)||links.length)))return null;
 return links.length===1?links[0]:'';
}
function skillPage(){
 const rows=(data.installed||[]).map(x=>'<div class="panel"><div class="line"><h3>'+esc(x.name)+'</h3><span class="pill '+(x.enabled?'green':'')+'">'+(x.enabled?'已启用':'已停用')+'</span><span class="spacer"></span><button class="outline" data-skill="'+(x.enabled?'disable':'enable')+'" data-name="'+esc(x.name)+'">'+(x.enabled?'停用':'启用')+'</button><button data-skill="remove" data-name="'+esc(x.name)+'">卸载</button></div><p class="muted">'+esc(x.source)+'</p><small>SHA-256 · '+esc(x.digest.slice(0,16))+'</small></div>').join('');
 return '<h1>Skills</h1><p class="muted">在独立咨询中输入“帮我安装这个 Skill”并附上 GitHub 链接，或在此添加。</p><form id="addSkill" class="line panel"><input type="url" class="spacer" required placeholder="GitHub 技能目录或 SKILL.md 地址" aria-label="Skill 地址"><button class="primary">预览安装</button></form><br><h2>我的技能 · 独立咨询</h2>'+ (rows||'<p class="hint">尚未安装外部技能。</p>')+'<br><h2>内置技能</h2>'+Object.entries(data.skills).map(([k,v])=>'<div class="panel"><h3>'+modes[k]+'</h3><p>'+v.map(x=>'<code class="pill">'+esc(x)+'</code>').join(' ')+'</p></div>').join('');
}
async function skillAction(kind,value){
 if(loading)return;
 if(!value)return toast('请附上一个公开的 GitHub 技能目录或 SKILL.md 链接');
 if(kind==='remove'&&!window.confirm('确定卸载 '+value+'？'))return;
 loading=true;
 try{
  if(kind==='preview')toast('正在获取技能内容…');
  const x=await api('actions',{action:'skill_'+kind,text:value,nonce:crypto.randomUUID()});
  if(kind==='preview'){
   $('#toast').hidden=true;
   const d=$('#skillDialog');
   d.querySelector('h2').textContent=(x.replace?'更新 ':'安装 ')+x.name;
   d.querySelector('small').textContent=x.source+' · SHA-256 '+x.digest;
   d.querySelector('pre').textContent=x.content;
   d.querySelector('.primary').textContent=x.replace?'覆盖并启用':'安装并启用';
   d.returnValue='';
   d.onclose=()=>{if(d.returnValue==='yes')skillAction('install',x.token)};
   d.showModal();
  }else{
   await refresh(true);
   toast(x.name+' '+({install:'已安装并启用，下次独立咨询生效',disable:'已停用',enable:'已启用',remove:'已卸载'})[kind]);
  }
 }catch(e){toast(e.message)}finally{loading=false}
}

function repairIntent(text){
 return /^(?:\/plan\b|fix\s+(?:issue|#)|(?:请|帮我|麻烦|开始|继续|直接|执行|自动|尝试|\s)*(?:修复|修一下|制定修复方案|解决这个问题)(?:一下|这个|该|这条|问题|编号|issue|[#＃\s0-9，。]|$))/i.test(text.trim())&&!/[?？]|怎么|如何|是否|能否|影响|为什么|不要|先别/.test(text);
}
function openRepair(text,number,lock=false){
 const d=$('#repair'),n=$('#repairNumber'),body=$('#repairText'),target=$('#repairTarget'),err=$('#repairError'),submit=$('#publishRepair');
 n.value=number||'';n.readOnly=lock;
 body.value=text.trim();
 let verified='',version=0,plan='';
 function reset(){version++;verified='';target.textContent=data.project;err.textContent='';submit.textContent='核对 Issue';submit.disabled=false}
 async function lookup(){
  const id=++version;
  submit.disabled=true;err.textContent='';
  try{
   if(!n.value){
    const resolved=await api('actions',{action:'repair_preview',text,nonce:crypto.randomUUID()});
    if(id!==version||!d.open)return;
    n.value=resolved.issue||'';
   }
   if(!n.value||!n.checkValidity()){err.textContent='请填写要修复的 Issue 编号';return}
   const num=n.value;
   const item=await api('actions',{action:'repair_preview',task:num,nonce:crypto.randomUUID()});
   if(id!==version||!d.open)return;
   verified=num;plan=item.plan||'';
   target.textContent=item.project+' #'+num+' · '+item.title+(item.pr?' · 原 PR #'+item.pr:'')+(plan?' · 当前方案 '+plan:'');
   submit.textContent=plan?'公开说明并重新制定方案':'公开说明并制定方案';
  }catch(e){if(id===version)err.textContent=e.message}
  finally{if(id===version)submit.disabled=false}
 }
 n.oninput=reset;
 $('#cancelRepair').onclick=()=>d.close();
 $('#repairForm').onsubmit=async e=>{
  e.preventDefault();
  if(verified!==n.value||!verified)return lookup();
  if(body.value.length>3500){err.textContent='请将说明缩短到 3500 字以内';return}
  if(!body.value.trim())return;
  submit.disabled=true;n.disabled=true;body.disabled=true;loading=true;
  try{
   const chat=detail?.chatId||'';
   const x=await api('actions',{action:'plan',task:verified,chat,plan,text:body.value,publish:true,nonce:crypto.randomUUID()});
   d.close();await go(chat||x.task);toast('已提交，进度将在任务卡更新');
  }catch(e){err.textContent=e.message}
  finally{submit.disabled=false;n.disabled=false;body.disabled=false;loading=false}
 };
 reset();d.showModal();if(n.value||(!lock&&text&&/[0-9]/.test(text)))lookup();
}
function messages(items){
 return items.map(m=>'<div class="message"><div class="line"><span class="avatar">'+(m.author==='Agent'?icon('agent'):esc(m.author[0]))+'</span><b>'+esc(m.author)+'</b><time>'+(m.created?new Date(m.created*1000).toLocaleString():'')+'</time></div><div class="prose">'+prose(m.body)+'</div></div>').join('');
}
const draftRequest='请根据本次讨论和 Issue，起草一段可公开的修复说明。只写问题、修复范围、验收条件和待确认项，不包含私聊原文、内部地址、密钥或日志，不要执行修复。';
function taskView(t,git){
 const {job,number,publicData,chat}=detail;
 const state=job?.state;
 const link=(path,label)=>'<a class="outline" target="_blank" rel="noopener" href="'+esc(git+path)+'">'+esc(label)+' ↗</a>';
 const actions=state==='fixing'?'正在修改代码和验证结果':job?.pending||busy(job||{})?'正在处理，进度自动更新':({
  needs_info:'请核对下方问题，补充必要信息',waiting_approval:'请审核当前方案，批准后才修改代码',
  waiting_merge:'请检查 PR 差异和 CI 结果，合入由维护者完成',done:'已确认合入，可继续私下复盘',
  failed:'执行异常，请核对日志、分支和 PR 后再操作',publishing:'正在发布，如长时间未更新请核对远端分支和 PR'
 })[state]||'可先私下讨论，确认范围后再公开发起修复';
 const canPlan=!job?.pending&&!busy(job||{})&&!['done','publishing','failed'].includes(state)&&(!job?.pr||publicData.tracked);
 const ready=canPlan&&state==='waiting_approval'&&publicData.plan_id===job.plan_id&&!job.pending;
 const latest=publicData?.messages.filter(m=>m.author==='Agent').at(-1);
 const analysis=ready&&latest?.body.includes(job.plan_id)?latest.body.split('### 分析结论').at(1)?.split('### 实施方案与验收')[0].trim():'';
 const versions=publicData?.versions||[];
 const controls=canPlan?'<button id="toRepair" class="'+(ready?'outline':'primary')+'">'+(ready?'调整方案':state==='needs_info'?'公开补充信息':job?.pr?'继续修改 PR':'发起修复')+'</button>':'';
 const history=detail.messages;
 const discussion=history.filter(m=>!['GitCode','Skills'].includes(m.author));
 const sources=history.filter(m=>['GitCode','Skills'].includes(m.author));
 const draft=history.at(-1)?.author==='Agent'&&chat?.state==='answered'&&history.slice().reverse().find(m=>m.author===data.actor)?.body===draftRequest;
 return '<div class="detail"><div class="line"><h2>'+title(job||t)+'</h2><span class="spacer"></span>'+
  (number?link('/issues/'+number,'Issue #'+number):'')+(job?.pr?(data.mock?'PR #'+esc(job.pr):link('/pull/'+job.pr,'PR #'+job.pr)):'')+'</div>'+
  '<div class="panel mission"><div class="line"><b>'+(job?.pr?'PR 跟进':job?.mode==='plan'?'修复任务':'Issue 协作')+'</b>'+(job?status(job):'')+'<span class="muted">'+actions+'</span></div>'+
  (ready&&analysis?'<div class="prose">'+prose(analysis)+'</div>':'')+
  (ready?'<div class="version">当前方案 · '+esc(job.plan_id)+'</div><div class="prose">'+prose(publicData.plan)+'</div>':
  latest&&['needs_info','waiting_merge','done','answered'].includes(state)?'<div class="prose">'+prose(latest.body)+'</div>':'')+
  (job?.pr&&!publicData.tracked&&state!=='done'?'<p>旧任务缺少机器人提交记录，暂时只能查看和讨论。</p>':'')+
  '<div class="line controls">'+(ready?'<button id="approve" class="primary">批准修复</button>':'')+controls+
  (canPlan&&number&&!busy(chat||{})?'<button id="draft">根据讨论起草说明</button>':'')+'</div>'+
  (versions.length>1?'<details><summary>历史方案 · 最近 '+(versions.length-1)+' 版</summary>'+versions.slice(1).map(v=>'<p class="version">'+esc(v.plan_id)+'</p><div class="prose">'+prose(v.plan)+'</div>').join('')+'</details>':'')+
  (publicData?'<details><summary>查看任务记录与回写内容</summary>'+messages(publicData.messages)+'</details>'+progress(publicData):'')+'</div>'+
  '<div class="line"><h2>私人讨论</h2>'+(chat?status(chat):'')+'<small>仅工作台可见</small></div>'+
  (sources.length?'<details><summary>读取记录 · '+esc(sources.at(-1).body)+'</summary>'+messages(sources.slice(0,-1))+'</details>':'')+
  messages(discussion)+(draft&&canPlan?'<button class="outline" id="useDraft">编辑草稿并预览公开内容</button>':'')+
  (chat?progress():'')+(busy(chat||{})?'<p class="panel">正在处理私聊…</p>':compose(t))+'</div>';
}
function content(){
if(page==='home')return '<div class="home"><div class="hero">'+mark+'<h1>今天想完成什么研发任务？</h1><p class="muted">直接提问，或输入 Issue 编号让 Agent 结合源码分析</p></div>'+compose()+'<div class="chips">'+[['chat','项目咨询'],['code','分析代码'],['bug','修复 Issue'],['tasks','待处理 Issue'],['repo','近期变更']].map(([i,s],n)=>'<button data-example="'+n+'">'+icon(i)+s+'</button>').join('')+'</div><div class="line"><h2>最近任务</h2><span class="spacer"></span><button data-go="tasks">查看全部 '+icon('arrow')+'</button></div><div class="list">'+list()+'</div></div>';
if(page==='tasks'||page==='approve')return '<h1>'+names[page]+'</h1>'+(page==='tasks'?'<div class="line tabs">'+Object.entries({all:'全部',busy:'执行中',git:'GitCode',local:'独立咨询',failed:'失败'}).map(([i,s])=>'<button data-filter="'+i+'" class="'+(i===filter?'active':'')+'">'+s+'</button>').join('')+'<span class="spacer"></span><input type="search" placeholder="搜索标题或编号" aria-label="搜索" value="'+esc(query)+'"></div>':'<p class="muted">审核方案和验收条件，确认后才启动代码修改。</p>')+'<div class="list">'+list()+'</div>';
const git='https://gitcode.com/'+data.project;
if(page==='agent')return '<h1>Agent</h1><div class="panel"><div class="line">'+mark+'<h2>OpenHands</h2></div><p>当前模型　'+esc(data.model)+'</p><p>执行环境　'+(data.mock?'模拟运行':'Docker 临时容器')+'</p><p>项目机器人　@'+esc(data.bot)+'</p><p>模型与凭证由服务器管理员配置。</p></div>';
if(page==='repo')return '<h1>项目空间</h1><div class="panel"><h2>'+esc(data.project)+'</h2><p>目标分支　'+esc(data.branch)+'</p><p>鉴权方式　'+(data.auth==='project'?'GitCode 项目角色':'静态白名单')+'</p><p>操作员　'+esc(data.actor)+' · '+esc(data.role)+'</p><p><a class="outline" target="_blank" rel="noopener" href="'+esc(git)+'">打开 GitCode 项目 ↗</a></p></div>';
if(page==='skills')return skillPage();
const t=data.tasks.find(x=>x.issue===page);if(!t||!detail)return '正在读取任务…';
return taskView(t,git)}
function render(){
const count=data.tasks.filter(t=>t.state==='waiting_approval').length;
root.innerHTML='<div class="shell"><aside><div class="brand">'+mark+'Forge <small>研发工作台</small></div>'+nav('new','新建任务','primary')+Object.entries(names).map(([n,s])=>nav(n,s+(n==='approve'&&count?'<span class="count">'+count+'</span>':''))).join('')+'<div class="section">最近任务</div>'+visibleTasks().slice(0,6).map(t=>'<button class="recent" data-go="'+esc(t.issue)+'">'+icon(local(t)?'chat':'repo')+'<span>'+title(t)+'</span></button>').join('')+'<div class="spacer"></div><div class="user"><span class="avatar">'+esc(data.actor[0])+'</span><b class="ellipsis">'+esc(data.actor)+'</b><button id="logout" title="退出登录">'+icon('logout')+'</button></div></aside><section><header><button id="menu" aria-label="菜单">'+icon('menu')+'</button>'+icon('repo')+'<span class="project">'+esc(data.project)+'</span><span class="spacer"></span><span class="pill '+(data.mock?'orange':'green')+'">'+(data.mock?'模拟':'真实环境')+'</span></header><div class="content">'+content()+'</div></section></div>'}
async function refresh(force=false){
if(!key)return;const id=++seq;
try{
 const next=await api('state'),t=next.tasks.find(x=>x.issue===page);
 let d=null;
 if(t){
  const first=await api('tasks/'+page);
  const number=local(t)?t.number||first.reference:page;
  const job=next.tasks.find(x=>x.issue===number);
  const chatId=local(t)?page:t.chat;
  const chat=next.tasks.find(x=>x.issue===chatId);
  const priv=local(t)?first:chat?await api('tasks/'+chatId):{messages:[],phases:[]};
  const publicData=job?(local(t)?await api('tasks/'+number):first):null;
  d={...priv,job,number,chatId,chat,publicData};
 }
 if(id!==seq)return;
sessionStorage.setItem('wb',key);
if(!force&&((!d&&document.activeElement?.matches('textarea,input,select'))||(!d&&$('#compose textarea')?.value)||$('#repair')?.open||$('#skillDialog')?.open||$('#confirm').open))return;
if(force||JSON.stringify(data)!==JSON.stringify(next)||JSON.stringify(detail)!==JSON.stringify(d)){const box=$('#compose textarea');
 const saved=!force&&box?{value:box.value,focus:document.activeElement===box,start:box.selectionStart,end:box.selectionEnd}:null;
 const expanded=!force&&Array.from(document.querySelectorAll?.('details')||[],el=>el.open);
 const answered=!force&&d?.chat&&detail?.chat&&busy(detail.chat)&&!busy(d.chat);
 data=next;detail=d;render();
 if(expanded)document.querySelectorAll?.('details').forEach((el,i)=>el.open=!!expanded[i]);
 const fresh=$('#compose textarea');
 if(saved&&fresh){
  fresh.value=saved.value;
  if(saved.focus){fresh.focus({preventScroll:true});fresh.setSelectionRange(saved.start,saved.end)}
 }
 if(answered&&window.innerHeight+window.scrollY>document.body?.scrollHeight-900)fresh?.scrollIntoView({block:'end'});
 }}
catch(e){toast(e.message)}}
async function go(n){page=n==='new'?'home':n;query='';filter='all';await refresh(true);window.scrollTo(0,0);if(n==='new')$('textarea')?.focus()}
async function send(action,text,task,plan=''){
if(loading)return;loading=true;try{const x=await api('actions',{task,action,text,plan,nonce:crypto.randomUUID()});await go(action==='approve'?page:x.task);
 if(action==='ask')$('.detail')?.scrollIntoView({block:'end'});
 toast(action==='approve'?'已提交审批':'已提交私聊')}catch(e){toast(e.message)}finally{loading=false}}
root.onsubmit=e=>{e.preventDefault();
if(e.target.id==='addSkill')return skillAction('preview',$('#addSkill input').value.trim());
if(e.target.id==='compose'){
 const url=installIntent($('textarea').value);
 if(url!==null)return skillAction('preview',url)
}
if(e.target.id==='login'){key=$('#login input').value.trim();refresh(true);return}
const mode=$('#mode')?.value,text=$('textarea').value;
const number=mode?(mode==='ask'?'':$('#issue').value):detail?.number;
if(mode==='plan'||(mode!=='issue'&&(!detail?.job||detail.job.mode==='consult')&&repairIntent(text)))return openRepair(text,number,!!number);
return send('ask',text,number||detail?.chatId||'')};
root.onchange=e=>{if(e.target.id==='mode'){const b=e.target.value==='ask';$('#issue').hidden=b;$('#issue').required=!b;$('#hint').textContent=b?'输入 #编号 可读取当前项目的 Issue 和评论，回答仅在工作台可见。':e.target.value==='issue'?'读取指定 Issue，仅在工作台回答。':'公开前可核对目标和修复说明。'}};
root.oninput=e=>{if(e.target.type==='search'){query=e.target.value;$('.list').innerHTML=list()}};
root.onclick=e=>{const b=e.target.closest('button');if(!b){$('aside')?.classList.remove('show');return}
if(b.dataset.skill)return skillAction(b.dataset.skill,b.dataset.name);if(b.dataset.go)return go(b.dataset.go);if(b.id==='logout')return login();if(b.id==='menu')return $('aside').classList.toggle('show');
if(b.dataset.filter){filter=b.dataset.filter;render()}
if(b.dataset.example){let n=Number(b.dataset.example);$('#mode').value=n===2?'plan':'ask';$('#mode').dispatchEvent(new Event('change',{bubbles:true}));$('textarea').value=['请结合源码解释 load_dotenv() 如何处理已有的环境变量。','请梳理这个项目的核心目录、关键调用关系和测试入口。','请分析这个 Issue，检查信息是否充分，并给出修复方案与验收条件。','列出最近一页未解决的 Issue，核对前 3 条的关联 PR，给出处理建议。','请查看目标分支最近 5 次提交，归纳变化并标出提交号。'][n];$(n===2?'#issue':'textarea').focus()}
if(b.id==='draft'){
 if($('#compose textarea')?.value.trim())return toast('请先发送或清空输入框里的私聊草稿');
 return send('ask',draftRequest,detail.number)
}
if(b.id==='useDraft')return openRepair(detail.messages.at(-1).body,detail.number,true);
if(b.id==='toRepair')return openRepair(detail.job?.mode==='plan'?'':'请核对问题原因，给出修复方案、影响范围和验收条件。',detail.number,!!detail.number);
if(['approve','toRepair','useDraft'].includes(b.id)&&$('#compose textarea')?.value.trim())return toast('输入框中还有未发送的私聊，请先发送或清空');
if(b.id==='approve'){
 const id=detail.number,plan=detail.publicData.plan_id;
 $('#summary').textContent=data.project+' #'+id+' · '+plan+(detail.job.pr?' · 追加提交至 PR #'+detail.job.pr:'')+'\n\n'+detail.publicData.plan;
 const d=$('#confirm');d.returnValue='';
 d.onclose=()=>{if(d.returnValue==='yes')send('approve','',id,plan)};
 d.showModal()
}};
root.onkeydown=e=>{if(e.target.tagName==='TEXTAREA'&&e.key==='Enter'&&(e.ctrlKey||e.metaKey))e.target.form.requestSubmit()};
if(key)refresh(true);else login();setInterval(()=>{if(!document.hidden&&!loading)refresh()},3500);
