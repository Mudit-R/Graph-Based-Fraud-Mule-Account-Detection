import {evaluate} from './inference.mjs';

const $ = id => document.getElementById(id);
const fmt = new Intl.NumberFormat('en-US', {maximumFractionDigits: 2});
const points = value => (value * 100).toFixed(2);
const event = (from, to, hour, amount, kind) => ({from, to, hour, amount, kind});
const small = event('A','C',1,100,'PAYMENT');
const incoming = event('B','Q',2,440000,'CASH_IN');
const scenarios = [
  {label:'New receiver', amount:690000, kind:'TRANSFER', rows:[small]},
  {label:'Two active accounts', amount:690000, kind:'TRANSFER', rows:[small,incoming]},
  {label:'Multiple transfers', amount:180000, kind:'CASH_OUT', rows:[
    event('C','A',0,50000,'TRANSFER'),event('D','A',1,35000,'TRANSFER'),
    event('A','E',2,60000,'TRANSFER'),event('B','Q',1,20700,'PAYMENT'),event('R','B',2,80,'TRANSFER')]},
  {label:'Everyday purchase', amount:125, kind:'PAYMENT', rows:[small,event('A','D',2,45,'DEBIT'),event('Q','B',1,310,'PAYMENT')]}
];

function start(model) {
  let selected, analysis;
  const buttons = scenarios.map((scenario,i) => {
    const button = document.createElement('button');
    button.textContent = scenario.label;
    button.onclick = () => choose(i);
    $('scenarios').append(button);
    return button;
  });
  for (const kind of model.kinds) $('kind').add(new Option(kind.replace('_',' ').toLowerCase(), kind));

  function choose(index) {
    selected = index;
    buttons.forEach((b,i) => b.setAttribute('aria-pressed',String(index===i)));
    const {amount,kind,rows} = scenarios[index];
    $('amount').value = amount;
    $('kind').value = kind;
    $('threshold').value = model.threshold * 100;
    $('rows').replaceChildren();
    for (const row of rows) {
      const label = document.createElement('label');
      label.innerHTML = '<input type="checkbox" checked><span><b></b><small></small></span><strong></strong><span class="bars"></span>';
      label.querySelector('b').textContent = row.from+' → '+row.to;
      label.querySelector('small').textContent = (3-row.hour)+'h ago · '+row.kind.toLowerCase().replace('_',' ');
      label.querySelector('strong').textContent = fmt.format(row.amount);
      $('rows').append(label);
    }
    update();
  }
  function update() {
    const amount = $('amount').valueAsNumber;
    const threshold = $('threshold').valueAsNumber / 100;
    $('limit').textContent = points(threshold);
    $('download').disabled = !$('amount').validity.valid;
    if ($('download').disabled) {
      $('value').textContent = $('score').textContent = '—';
      $('decision').textContent = 'Enter an amount between 1 and 10,000,000.';
      $('flag').textContent = 'Check amount';
      $('effects').replaceChildren();
      document.documentElement.style.setProperty('--score', '0%');
      for (const bar of document.querySelectorAll('.bars')) bar.replaceChildren();
      return;
    }
    const target = event('A','B',3,amount,$('kind').value);
    const rows = [...$('rows').children];
    const history = scenarios[selected].rows.filter((_,i) => rows[i].firstChild.checked);
    const result = evaluate(model,target,history);
    const review = result.both >= threshold;
    analysis = {checkpoint:model.checkpoint, dataset:'Synthetic example', target, history, threshold, review, result};
    $('value').textContent = fmt.format(amount);
    $('score').textContent = points(result.both);
    $('flag').textContent = review ? 'Review' : 'Below threshold';
    document.body.classList.toggle('review',review);
    document.documentElement.style.setProperty('--score',points(result.both)+'%');
    document.documentElement.style.setProperty('--limit',points(threshold)+'%');
    $('decision').textContent = points(Math.abs(result.both-threshold))+' points '+(review?'at or above':'below')+' the review threshold.';
    $('history-count').textContent = history.length+' of '+rows.length+' included';
    rows.forEach((label,i) => {
      const record = [...result.sender,...result.receiver].find(x => x.row === scenarios[selected].rows[i]);
      const bars = label.querySelector('.bars');
      bars.replaceChildren();
      bars.title = record ? record.attention.map((a,j) => 'Head '+(j+1)+' · '+points(a)+'%').join(', ') : 'Excluded';
      bars.setAttribute('aria-label',bars.title);
      for (const weight of record?.attention ?? []) {
        const bar = document.createElement('i');
        bar.style.height = Math.max(1,weight*26)+'px';
        bars.append(bar);
      }
    });
    $('effects').replaceChildren();
    for (const [name,value] of [['Payment without histories',result.neither],['Sender history',result.senderEffect],['Receiver history',result.receiverEffect]]) {
      const line = document.createElement('div'), number = document.createElement('b');
      number.textContent = (value>0 && name!=='Payment without histories'?'+':'')+points(value);
      line.append(name,number);
      $('effects').append(line);
    }
  }
  $('download').onclick = () => {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([JSON.stringify(analysis,null,2)],{type:'application/json'}));
    link.download = 'sentinel-analysis.json';
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href),1000);
  };
  $('lab').addEventListener('input',update);
  $('reset').onclick = () => choose(selected);
  choose(0);
  $('lab').disabled = false;
  $('status').textContent = '●  Model ready · Local inference';
}

fetch('./model.json').then(response => {
  if (!response.ok) throw Error('Model unavailable');
  return response.json();
}).then(start).catch(() => { $('status').textContent = 'Model unavailable. Refresh to retry.'; });
