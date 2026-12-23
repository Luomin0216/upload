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
let ts=data.tasks.filter(t=>page==='approve'?t.state==='waiting_approval':page==='home'||((filter==='all'||(filter==='busy'?busy(t):filter==='git'?!local(t):filter==='local'?local(t):t.state===filter))&&((t.title||'')+' '+t.issue).toLowerCase().includes(query.toLowerCase())));
if(page==='home')ts=ts.slice(0,5);
return ts.map(row).join('')||'<div class="empty">'+(page==='home'?'发起第一条咨询，或等待 GitCode 事件进入工作台。':page==='approve'?'暂无待审批方案':'没有匹配的任务')+'</div>'}
function compose(t){return '<form id="compose" class="composer"><textarea aria-label="任务描述" required maxlength="3500" placeholder="'+(t?'补充信息或提出新的问题…':'例如，列出未解决的 Issue，查一下哪些已有 PR，哪些还需要处理…')+'"></textarea><footer>'+(t?'':'<select aria-label="任务类型" id="mode"><option value="ask">独立咨询</option><option value="issue">Issue 追问</option><option value="plan">制定修复方案</option></select><input id="issue" type="number" min="1" placeholder="Issue 编号" aria-label="Issue 编号" hidden>')+'<span class="spacer"></span>'+icon('agent')+' OpenHands <button class="primary send" title="发送任务" aria-label="发送任务">'+icon('send')+'</button></footer></form><div class="hint" id="hint">'+(t&&!local(t)?'修复说明将在确认后同步到 Issue，机器人回复对项目可见。':'输入 #编号 可读取当前项目的 Issue 和评论，回答仅在工作台可见。')+'</div>'}
const prose=s=>esc(s).split('```').map((part,i)=>i%2?'<pre>'+part+'</pre>':part.replace(/^#{1,5} (.*)$/gm,'<b>$1</b>').replace(/\*\*([^*\n]+)\*\*/g,'<b>$1</b>').replace(/`([^`\n]+)`/g,'<code>$1</code>')).join('');
function progress(){
const phase={authorization_passed:'通过身份校验',read_issue:'读取 Issue',read_comments:'读取讨论记录',analyzing:'开始分析',skills_selected:'已选择技能',clone_repository:'拉取仓库',repository_ready:'仓库已就绪',agent_running:'启动 Agent',container_start:'沙箱开始运行',container_exit:'沙箱退出',agent_result_ready:'已生成结果',push_blocked:'阻止推送',push_branch:'推送分支',branch_pushed:'分支已推送',create_pr:'创建 PR',write_comment:'回写评论',comment_written:'已回写评论'};
const rows=detail.phases.filter(p=>phase[p.phase]);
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
 return /(?:请|帮我|麻烦|开始|继续|执行|启动|尝试|直接|自动|^|\s)(?:帮我|开始|继续|执行|启动|尝试|直接|自动|进行|一下|\s)*(?:修复|修一下|解决这个问题|制定修复方案)|(?:^|\s)\/plan\b|\bfix\s+(?:issue|#)/i.test(text.trim());
}
function openRepair(text,number){
 const d=$('#repair'),n=$('#repairNumber'),body=$('#repairText'),target=$('#repairTarget'),err=$('#repairError'),submit=$('#publishRepair');
 const ids=[...new Set(Array.from(text.matchAll(/(?:[#＃]|issue\s*[:：]?|\/issues\/)\s*([1-9][0-9]*)/ig),x=>x[1]))];
 n.value=ids.length===1?ids[0]:ids.length?'':number||'';
 body.value=text.trim()||'请结合 Issue 原文、最新讨论和仓库代码分析问题，提出修复方案及验收条件。';
 let verified='',version=0;
 function reset(){version++;verified='';target.textContent=data.project;err.textContent='';submit.textContent='核对 Issue';submit.disabled=false}
 async function lookup(){
  if(!n.value||!n.checkValidity())return;
  const id=++version,num=n.value;
  submit.disabled=true;
  try{
   const item=await api('actions',{action:'repair_preview',task:num,nonce:crypto.randomUUID()});
   if(id!==version||!d.open)return;
   verified=num;target.textContent=item.project+' #'+num+' · '+item.title;
   submit.textContent='同步到 Issue 并制定方案';
  }catch(e){if(id===version)err.textContent=e.message}
  finally{if(id===version)submit.disabled=false}
 }
 n.oninput=reset;
 $('#cancelRepair').onclick=()=>d.close();
 $('#repairForm').onsubmit=async e=>{
  e.preventDefault();
  if(verified!==n.value||!verified)return lookup();
  if(!body.value.trim())return;
  submit.disabled=true;n.disabled=true;body.disabled=true;loading=true;
  try{
   const x=await api('actions',{action:'plan',task:verified,text:body.value,publish:true,nonce:crypto.randomUUID()});
   d.close();await go(x.task);toast('已进入 Issue 修复任务，等待网关回写');
  }catch(e){err.textContent=e.message}
  finally{submit.disabled=false;n.disabled=false;body.disabled=false;loading=false}
 };
 reset();d.showModal();if(n.value)lookup();
}

function content(){
if(page==='home')return '<div class="home"><div class="hero">'+mark+'<h1>今天想完成什么研发任务？</h1><p class="muted">直接提问，或输入 Issue 编号让 Agent 结合源码分析</p></div>'+compose()+'<div class="chips">'+[['chat','项目咨询'],['code','分析代码'],['bug','修复 Issue'],['tasks','待处理 Issue'],['repo','近期变更']].map(([i,s],n)=>'<button data-example="'+n+'">'+icon(i)+s+'</button>').join('')+'</div><div class="line"><h2>最近任务</h2><span class="spacer"></span><button data-go="tasks">查看全部 '+icon('arrow')+'</button></div><div class="list">'+list()+'</div></div>';
if(page==='tasks'||page==='approve')return '<h1>'+names[page]+'</h1>'+(page==='tasks'?'<div class="line tabs">'+Object.entries({all:'全部',busy:'执行中',git:'GitCode',local:'独立咨询',failed:'失败'}).map(([i,s])=>'<button data-filter="'+i+'" class="'+(i===filter?'active':'')+'">'+s+'</button>').join('')+'<span class="spacer"></span><input type="search" placeholder="搜索标题或编号" aria-label="搜索" value="'+esc(query)+'"></div>':'<p class="muted">审核方案和验收条件，确认后才启动代码修改。</p>')+'<div class="list">'+list()+'</div>';
const git='https://gitcode.com/'+data.project;
if(page==='agent')return '<h1>Agent</h1><div class="panel"><div class="line">'+mark+'<h2>OpenHands</h2></div><p>当前模型　'+esc(data.model)+'</p><p>执行环境　'+(data.mock?'模拟运行':'Docker 临时容器')+'</p><p>项目机器人　@'+esc(data.bot)+'</p><p>模型与凭证由服务器管理员配置。</p></div>';
if(page==='repo')return '<h1>项目空间</h1><div class="panel"><h2>'+esc(data.project)+'</h2><p>目标分支　'+esc(data.branch)+'</p><p>鉴权方式　'+(data.auth==='project'?'GitCode 项目角色':'静态白名单')+'</p><p>操作员　'+esc(data.actor)+' · '+esc(data.role)+'</p><p><a class="outline" target="_blank" rel="noopener" href="'+esc(git)+'">打开 GitCode 项目 ↗</a></p></div>';
if(page==='skills')return skillPage();
const t=data.tasks.find(x=>x.issue===page);if(!t||!detail)return '正在读取任务…';
return '<div class="detail"><div class="line">'+status(t)+'<span class="muted">'+(local(t)?'独立咨询':'GitCode #'+esc(page))+'</span><span class="spacer"></span>'+(!local(t)?'<a class="outline" target="_blank" rel="noopener" href="'+esc(git)+'/issues/'+esc(page)+'">查看 Issue ↗</a>':'')+(t.pr&&!data.mock?'<a class="outline" href="'+esc(git)+'/pull/'+esc(t.pr)+'" target="_blank" rel="noopener">PR #'+esc(t.pr)+' ↗</a>':'')+'</div><br><h1>'+title(t)+'</h1>'+progress()+detail.messages.map(m=>'<div class="message"><div class="line"><span class="avatar">'+(m.author==='Agent'?icon('agent'):esc(m.author[0]))+'</span><b>'+esc(m.author)+'</b><time>'+(m.created?new Date(m.created*1000).toLocaleString():'')+'</time></div><div class="prose">'+prose(m.body)+'</div></div>').join('')+(!busy(t)&&t.mode!=='plan'&&!['waiting_merge','done','publishing'].includes(t.state)?'<button class="outline repair-link" id="toRepair">转入 Issue 修复</button>':'')+(busy(t)?'<p class="panel">正在处理，请稍候。此页面会自动更新。</p>':'')+(t.state==='failed'?'<p class="panel">任务执行失败，请核对 agent.log 和远端分支、PR 状态后再处理。</p>':'')+(t.state==='waiting_approval'&&detail.plan_id===t.plan_id?'<div class="panel approval"><h3>等待审批 · '+esc(t.plan_id)+'</h3><div class="prose">'+prose(detail.plan)+'</div><button id="approve" class="primary">批准修复</button> <button id="revise">修改方案</button></div>':'')+(!busy(t)&&!['done','waiting_merge','publishing','failed'].includes(t.state)?compose(t):'')+'</div>'}
function render(){
const count=data.tasks.filter(t=>t.state==='waiting_approval').length;
root.innerHTML='<div class="shell"><aside><div class="brand">'+mark+'Forge <small>研发工作台</small></div>'+nav('new','新建任务','primary')+Object.entries(names).map(([n,s])=>nav(n,s+(n==='approve'&&count?'<span class="count">'+count+'</span>':''))).join('')+'<div class="section">最近任务</div>'+data.tasks.slice(0,6).map(t=>'<button class="recent" data-go="'+esc(t.issue)+'">'+icon(local(t)?'chat':'repo')+'<span>'+title(t)+'</span></button>').join('')+'<div class="spacer"></div><div class="user"><span class="avatar">'+esc(data.actor[0])+'</span><b class="ellipsis">'+esc(data.actor)+'</b><button id="logout" title="退出登录">'+icon('logout')+'</button></div></aside><section><header><button id="menu" aria-label="菜单">'+icon('menu')+'</button>'+icon('repo')+'<span class="project">'+esc(data.project)+'</span><span class="spacer"></span><span class="pill '+(data.mock?'orange':'green')+'">'+(data.mock?'模拟':'真实环境')+'</span></header><div class="content">'+content()+'</div></section></div>'}
async function refresh(force=false){
if(!key)return;const id=++seq;
try{let next=await api('state'),d=names[page]?null:await api('tasks/'+page);if(id!==seq)return;
sessionStorage.setItem('wb',key);
if(!force&&(document.activeElement?.matches('textarea,input,select')||$('textarea')?.value||$('#repair')?.open||$('#skillDialog')?.open||$('#confirm').open))return;
if(force||JSON.stringify(data)!==JSON.stringify(next)||JSON.stringify(detail)!==JSON.stringify(d)){const expanded=!force&&$('details')?.open;data=next;detail=d;render();if(expanded&&$('details'))$('details').open=true}}
catch(e){toast(e.message)}}
async function go(n){page=n==='new'?'home':n;query='';filter='all';await refresh(true);window.scrollTo(0,0);if(n==='new')$('textarea')?.focus()}
async function send(action,text,task,plan=''){
if(loading)return;loading=true;try{const x=await api('actions',{task,action,text,plan,nonce:crypto.randomUUID()});await go(x.task);toast('任务已入队')}catch(e){toast(e.message)}finally{loading=false}}
root.onsubmit=e=>{e.preventDefault();
if(e.target.id==='addSkill')return skillAction('preview',$('#addSkill input').value.trim());
if(e.target.id==='compose'){
 const url=installIntent($('textarea').value);
 if(url!==null)return skillAction('preview',url)
}
if(e.target.id==='login'){key=$('#login input').value.trim();refresh(true);return}
const mode=$('#mode')?.value,text=$('textarea').value;
const active=data.tasks.find(t=>t.issue===page);
if(mode==='plan'||(active&&!local(active)&&active.mode==='plan')||repairIntent(text)){
 const number=mode?(mode==='ask'?'':$('#issue').value):(active&&!local(active)?page:detail?.reference);
 return openRepair(text,number);
}
send('ask',text,mode?(mode==='ask'?'':$('#issue').value):page)};
root.onchange=e=>{if(e.target.id==='mode'){const b=e.target.value==='ask';$('#issue').hidden=b;$('#issue').required=!b;$('#hint').textContent=b?'输入 #编号 可读取当前项目的 Issue 和评论，回答仅在工作台可见。':'修复请求发送前可核对公开内容。机器人回复会回写 GitCode。'}};
root.oninput=e=>{if(e.target.type==='search'){query=e.target.value;$('.list').innerHTML=list()}};
root.onclick=e=>{const b=e.target.closest('button');if(!b){$('aside')?.classList.remove('show');return}
if(b.dataset.skill)return skillAction(b.dataset.skill,b.dataset.name);if(b.dataset.go)return go(b.dataset.go);if(b.id==='logout')return login();if(b.id==='menu')return $('aside').classList.toggle('show');
if(b.dataset.filter){filter=b.dataset.filter;render()}
if(b.dataset.example){let n=Number(b.dataset.example);$('#mode').value=n===2?'plan':'ask';$('#mode').dispatchEvent(new Event('change',{bubbles:true}));$('textarea').value=['请结合源码解释 load_dotenv() 如何处理已有的环境变量。','请梳理这个项目的核心目录、关键调用关系和测试入口。','请分析这个 Issue，检查信息是否充分，并给出修复方案与验收条件。','列出最近一页未解决的 Issue，核对前 3 条的关联 PR，给出处理建议。','请查看目标分支最近 5 次提交，归纳变化并标出提交号。'][n];$(n===2?'#issue':'textarea').focus()}
if(b.id==='toRepair')return openRepair($('textarea')?.value||'',page.startsWith('w-')?detail.reference:page);
if(b.id==='revise')$('textarea').focus();
if(b.id==='approve'){const id=page,plan=detail.plan_id;$('#summary').textContent=detail.plan;let d=$('#confirm');d.returnValue='';d.onclose=()=>{if(d.returnValue==='yes')send('approve','',id,plan)};d.showModal()}};
root.onkeydown=e=>{if(e.target.tagName==='TEXTAREA'&&e.key==='Enter'&&(e.ctrlKey||e.metaKey))e.target.form.requestSubmit()};
if(key)refresh(true);else login();setInterval(()=>{if(!document.hidden&&!loading)refresh()},3500);
