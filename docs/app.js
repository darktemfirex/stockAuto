'use strict';
const $ = id => document.getElementById(id);
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => '&#'+c.charCodeAt(0)+';');
const num = n => n == null || n === '' ? '—' : Number(n).toLocaleString('ko-KR');
const money = (n,us=false) => n == null ? '—' : us ? Number(n).toLocaleString('en-US',{style:'currency',currency:'USD'}) : num(Math.round(n))+'원';
const tone = n => n>0?'up':n<0?'down':'';
const signed = n => (n>0?'+':'')+money(n);
const profit = (n,base) => signed(n)+(base?' ('+(100*n/base).toFixed(2)+'%)':'');
const row = (left,right) => `<div class="row"><div>${left}</div><div>${right}</div></div>`;
const panel = (title,body) => `<section class="panel"><h2>${title}</h2>${body}</section>`;
const select = (id,values,current) => `<select aria-label="${id}" id="${id}">`+
  Object.entries(values).map(([k,v])=>`<option value="${esc(k)}" ${k===current?'selected':''}>${esc(v)}</option>`).join('')+'</select>';
const key='stockAuto.server.v1';
let server='', info, view='balance', account='all', serial=0, promptInstall;
let filters={기간:'',계좌:'',시장:'',구분:''};
if('serviceWorker' in navigator) navigator.serviceWorker.register('./sw.js').catch(()=>{});
window.addEventListener('beforeinstallprompt',event=>{
  event.preventDefault(); promptInstall=event; $('install').textContent='앱 설치';
});
$('install').onclick=async()=>{
  if(!promptInstall){ $('guide').hidden=!$('guide').hidden; return; }
  await promptInstall.prompt(); promptInstall=null; $('install').textContent='앱 설치 방법';
};
function address(text){
  const value=text.trim();
  const url=new URL(value.includes('://')?value:'https://'+value);
  if(url.protocol!=='https:' || !/^[a-z0-9-]+\.[a-z0-9-]+\.ts\.net$/.test(url.hostname)
     || url.username || url.password || (url.port && url.port!=='10000')) throw Error('Tailscale 서버 주소를 확인하세요.');
  return 'https://'+url.hostname+':10000';
}
async function api(path,body){
  let response;
  try{
    response=await fetch(server+'/stockauto/api/v1/'+path,{
      method:body?'POST':'GET',cache:'no-store',credentials:'omit',redirect:'error',
      headers:{'X-StockAuto':'1',...(body?{'Content-Type':'application/json'}:{})},
      body:body?JSON.stringify(body):undefined,signal:AbortSignal.timeout(90000)
    });
  }catch{
    throw Error('서버에 연결할 수 없습니다. Tailscale과 로컬 네트워크 권한을 확인하고 집 PC에서 최신 웹서버를 실행하세요.');
  }
  if(response.status===403) throw Error('집 PC에 등록된 Tailscale 계정으로 연결하세요.');
  if(!response.ok) throw Error('요청을 처리하지 못했습니다. 집 PC 서버를 확인하세요. ('+response.status+')');
  return response.json();
}
function setup(){
  serial++; $('dashboard').hidden=true; $('setup').hidden=false; $('content').replaceChildren();
  $('message').textContent=''; $('forget').hidden=!$('host').value;
}
$('settings').onclick=setup;
$('forget').onclick=()=>{
  localStorage.removeItem(key); server=''; $('host').value=''; info=null; setup();
};
async function connect(){
  const id=++serial;
  $('message').textContent='집 PC에 연결 중…';
  $('forget').hidden=false;
  try{
    server=address($('host').value);
    const data=await api('info');
    if(id!==serial) return;
    info=data; localStorage.setItem(key,server);
    $('host').value=server; $('setup').hidden=true; $('dashboard').hidden=false;
    account='all'; load('balance');
  }catch(error){ if(id===serial) $('message').textContent=error.message; }
}
$('connect').onsubmit=e=>{e.preventDefault();connect();};
function assetTrend(trend){
  const {start,end,first,last,low,high,points}=trend;
  const detail = '<small>기록 '+points.length+'일 · 입출금 포함</small>';
  if(points.length===1) return panel('총자산 추이 · 최근 1년',detail+'<p>'+esc(start)+' · '+money(first)+'</p>');
  const coords=points.map(([x,y])=>Number(x)+','+Number(y)).join(' ');
  const graph=`<svg class="asset-trend" viewBox="0 0 600 120" preserveAspectRatio="none" role="img"
    aria-label="총자산 최저 ${money(low)} 최대 ${money(high)}">
    <polyline points="${coords}" fill="none" stroke="currentColor" stroke-width="2.5"
      vector-effect="non-scaling-stroke" stroke-linejoin="round"/></svg>`;
  return panel('총자산 추이 · 최근 1년',detail+'<div class="'+tone(last-first)+'"><b>'+profit(last-first,first)+'</b></div>'+
    graph+row('<small>'+esc(start)+'</small>'+money(first),'<small>'+esc(end)+'</small>'+money(last)));
}
function balance(data){
  let body=select('잔고계좌',{all:'전체계좌',...info.accounts},account);
  body+='<div class="stats"></div>';
  if(data.missing.length){
    body+=panel('일부 잔고 조회 실패','<p>'+data.missing.map(m=>m==='kr'?'국내':'미국').join('·')+' 잔고를 확인할 수 없어 총자산을 표시하지 않습니다.</p>');
  }else{
    body+=`<section class="hero"><small>총자산 · 원화 기준</small><strong>${money(data.total)}</strong>
    <div class="stats"><div><small>평가손익</small><b>${profit(data.pnl,data.cost)}</b></div>
    <div><small>전일 대비</small><b>${data.daily?.[1]?profit(...data.daily):'—'}</b></div></div></section>`;
  }
  if(data.trend?.points?.length) body+=assetTrend(data.trend);
  for(const [market,title] of [['kr','국내주식'],['us','미국주식']]){
    if(data.missing.includes(market)) continue;
    const list=data.positions.filter(r=>r.market===market);
    body+=panel(title+' · '+list.length+'종목',list.map(r=>row(
      `<b>${esc(r.name||r.code)}</b><small>${esc(r.code)} · ${num(r.qty)}주</small>`,
      `<b>${money(r.amount)}</b><small class="${tone(r.pnl)}">${signed(r.pnl)} · ${num(r.rate)}%</small>`+
      (r.change==null?'':`<small>전일 ${signed(r.change)} ${esc(r.today)}</small>`)
    )).join('')||'<p>보유 종목이 없습니다.</p>');
  }
  const labels={tot_aet_amt:'국내 총자산',dca:'예수금',nxt_dd_dca:'D+1 예수금',nxt2_dd_dca:'D+2 예수금',
    drn_pbl_amt:'인출 가능',nas_amt:'순자산',eal_amt_sum:'미국 주식 평가금액',krw_dca:'외화 예수금',fx:'적용 환율'};
  body+='<details class="panel"><summary>자세히 보기</summary>'+Object.entries(data.cash)
    .map(([k,v])=>row(labels[k],k==='fx'?num(v)+'원':money(v))).join('')+'</details>';
  $('content').innerHTML=body;
  $('잔고계좌').onchange=e=>{account=e.target.value;load(view);};
}
function journal(rows){
  const opts={기간:{'':'전체 기간',...Object.fromEntries(rows.map(r=>[r.time.slice(0,7),r.time.slice(0,7)]))},
    계좌:{'':'전체계좌',...info.accounts},시장:{'':'전체 시장',KRW:'국내',USD:'미국'},구분:{'':'매수·매도',buy:'매수',sell:'매도'}};
  const match=(key,v)=>!filters[key]||filters[key]===v;
  const list=rows.filter(r=>match('기간',r.time.slice(0,7))&&match('계좌',r.account)&&match('시장',r.currency)&&match('구분',r.side));
  let html='<div class="filters">'+Object.entries(opts).map(([k,v])=>select(k,v,filters[k])).join('')+'</div>';
  const sides={buy:'매수',sell:'매도'};
  html+=panel('주문 접수 합계',Object.entries(sides).map(([k,title])=>{
    const ok=list.filter(r=>r.ok&&r.side===k);
    const sum=c=>ok.filter(r=>r.currency===c).reduce((a,r)=>a+r.qty*r.price,0);
    return row(title+' '+ok.length+'건',money(sum('KRW'))+' · '+money(sum('USD'),true));
  }).join('')+`<p>접수 확인 필요 ${list.filter(r=>!r.ok).length}건 · 지정가 기준입니다. 실제 체결은 나무 앱에서 확인하세요.</p>`);
  let day='';
  for(const r of list){
    const us=r.currency==='USD';
    if(day!==r.time.slice(0,10)){day=r.time.slice(0,10);html+='<h2>'+esc(day)+' · KST</h2>';}
    html+=`<article>${row('<b>'+sides[r.side]+' · '+esc(r.name||r.symbol)+'</b><small>'+esc(r.symbol)+' · '+(us?'미국':'국내')+'</small>',
      '<b>'+money(r.price*r.qty,us)+'</b><small>'+num(r.qty)+'주 × '+money(r.price,us)+'</small>')}
      <small>${esc(r.time.slice(11))} · ${esc(info.accounts[r.account])} · ${esc(r.result)}</small>
      <p>${esc(r.reason)}</p><p class="memo">${esc(r.note)}</p>
      <details><summary>${r.note?'의견 수정':'+ 내 의견 작성'}</summary>
      <form data-id="${esc(r.id)}"><textarea aria-label="내 의견" maxlength="2000" rows="4">${esc(r.note)}</textarea>
      <button>의견 저장</button><p>비워 저장하면 의견이 삭제됩니다.</p></form></details><small role="status"></small></article>`;
  }
  $('content').innerHTML=html+(list.length?'':panel('주문 기록 없음','<p>해당 조건에 맞는 자동매매 주문이 없습니다.</p>'));
  for(const k in opts) $(k).onchange=e=>{filters[k]=e.target.value;journal(rows);};
  for(const form of document.querySelectorAll('form[data-id]')) form.onsubmit=async event=>{
    event.preventDefault();
    const article=form.closest('article'), status=article.querySelector('[role=status]'),button=form.querySelector('button');
    const r=rows.find(r=>r.id===form.dataset.id);
    button.disabled=true;status.textContent='저장 중…';
    try{
      const saved=await api('note',{id:r.id,note:form.querySelector('textarea').value});
      r.note=saved.note; article.querySelector('.memo').textContent=r.note;
      article.querySelector('details').open=false;
      article.querySelector('summary').textContent=r.note?'의견 수정':'+ 내 의견 작성';
      status.textContent=r.note?'저장했습니다.':'삭제했습니다.';
    }catch(error){status.textContent=error.message;}finally{button.disabled=false;}
  };
}

function rules(data){
  const names={'305050':'ACE 코스피','122630':'KODEX 레버리지','494310':'KODEX 반도체레버리지'};
  const labels=keys=>keys.map(k=>esc(info.accounts[k])).join(' · ');
  const range=times=>times.map(t=>t.map(n=>String(n).padStart(2,'0')).join(':')).join('–');
  let html=panel('매도 대기 현황',row('미국장',data.armed?'고점 기록 중':'고점 도달 전')+
    row('국내장',data.pending?'전량 매도 대기':'대기 주문 없음')+'<button id="signal">최근 RSI 조회</button><p id="reading"></p>');
  for(const market of ['us','kr']){
    const us=market==='us', times=us?data.usWindows:data.krWindows;
    html+=panel(us?'미국장 · ET':'국내장 · KST',
      Object.entries(data[market]).map(([s,v])=>row(esc(names[s]?names[s]+' ('+s+')':s),'<b>'+num(v)+'%</b>')).join('')+
      row('매수 '+(us?'15:30':'15:20'),labels(us?data.usAccounts:data.krBuy))+
      row('매도 '+(us?'10:00':'09:30'),labels(us?data.usAccounts:data.krSell))+
      '<p>'+(us?esc(data.signal)+' 전일 종가·장중 RSI 비교. 매수는 매도 1호가, 매도는 매수 1호가 기준 지정가입니다.':'QQQ 최근 두 미국 거래일의 종가 RSI 비교. 현재가 지정가로 주문합니다.')+'</p>'+
      '<small>실행 허용 시간 · 매수 '+range(times.buy)+' / 매도 '+range(times.sell)+'</small>');
  }
  $('content').innerHTML=html+panel('단계별 매수 · RSI(14)',data.stages.map(([t,v])=>row('RSI '+num(t)+' 하향 돌파','기준 예수금 '+num(v*100)+'%')).join('')+
    '<p>시장·계좌별 첫 매수 때의 예수금을 기준으로 합니다. 한 번에 여러 단계를 통과하면 비율을 합산하고, 전량 매도 전까지 완료한 단계는 건너뜁니다.</p>')+
    panel('전량 매도',`<p>${esc(data.signal)} 마감 RSI가 ${num(data.arm)} 이상을 기록한 뒤 처음 ${num(data.trigger)} 이하로 내려오면 미국 보유분을 매도하고 다음 국내장에 국내 보유분을 매도합니다. 두 계좌의 모든 보유 종목이 대상입니다.</p>`);
  $('signal').onclick=async event=>{
    const line=$('reading'),button=event.target;button.disabled=true;line.textContent='조회 중…';
    try{
      const s=await api('signal');
      line.textContent=s.signal?`${s.signal} RSI ${s.value.toFixed(1)} · ${money(s.price,true)} · ${s.date} 시세 기준 참고값`:'예시 모드입니다.';
    }catch(error){line.textContent=error.message;}finally{button.disabled=false;}
  };
}
async function load(page){
  const id=++serial;view=page;
  document.querySelectorAll('[data-view]').forEach(b=>b.setAttribute('aria-current',String(b.dataset.view===page)));
  $('stamp').textContent='집 PC에서 불러오는 중…'; $('content').replaceChildren();
  try{
    const data=await api(page+(page==='balance'?'?acct='+encodeURIComponent(account):''));
    if(id!==serial) return;
    ({balance,journal,rules})[page](data);
    $('stamp').textContent=(info.demo?'예시 데이터 · ':'')+new Date().toLocaleTimeString('ko-KR')+' 조회';
  }catch(error){
    if(id!==serial) return;
    $('stamp').textContent='조회 실패'; $('content').textContent=error.message;
  }
}
document.querySelectorAll('[data-view]').forEach(b=>b.onclick=()=>load(b.dataset.view));
$('refresh').onclick=()=>load(view);
// A private launch link can provision the server without publishing its address.
const launch = new URLSearchParams(location.hash.slice(1));
const initialServer = launch.get('server');
if (initialServer) {
  history.replaceState(null, '', location.pathname + location.search);
}
$('host').value=initialServer || localStorage.getItem(key) || '';
if($('host').value) connect();
