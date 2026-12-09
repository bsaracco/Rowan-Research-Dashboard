"""Generate a public research explorer. No API key or raw author data is published."""
import csv
import datetime as dt
import json
import os
import re
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from decimal import Decimal, InvalidOperation

ROWAN = 'I44265643'
MIN_YEAR = 2013
BASE = 'https://api.openalex.org/'

def fetch(endpoint, params):
    key = os.environ.get('OPENALEX_API_KEY')
    if not key:
        raise SystemExit('Missing OPENALEX_API_KEY repository secret.')
    request = Request(BASE + endpoint + '?' + urlencode(params), headers={
        'Authorization': 'Bearer ' + key, 'Accept': 'application/json',
        'User-Agent': 'RowanResearchExplorer/1.0'})
    for attempt in range(5):
        try:
            with urlopen(request, timeout=90) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code not in (429, 500, 502, 503, 504) or attempt == 4:
                raise SystemExit(f'OpenAlex HTTP {error.code}. No deployment performed.') from None
            time.sleep(min(60, 2**(attempt+1)))
        except (URLError, TimeoutError):
            if attempt == 4:
                raise SystemExit('OpenAlex connection failed. No deployment performed.') from None
            time.sleep(2**(attempt+1))

def doi_key(value):
    return re.sub(r'^(https?://(dx\.)?doi\.org/|doi:\s*)', '', (value or '').strip(), flags=re.I).lower()

def read_agreements(path):
    # Only publicly approved records. Blank amount = covered, value unknown.
    data = {}
    if not path.exists():
        return data
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not {'doi','publisher','apc_avoided_usd'}.issubset(reader.fieldnames or []):
            raise SystemExit('agreements.csv needs doi,publisher,apc_avoided_usd headers')
        for row in reader:
            doi = doi_key(row['doi'])
            if not doi.startswith('10.') or '/' not in doi or doi in data:
                raise SystemExit('Invalid or duplicate DOI in agreements.csv')
            raw = row['apc_avoided_usd'].strip()
            try:
                amount = Decimal(raw) if raw else None
                if amount is not None and (not amount.is_finite() or amount < 0):
                    raise ValueError()
            except (InvalidOperation, ValueError):
                raise SystemExit('Invalid APC amount in agreements.csv; use nonnegative USD or blank') from None
            data[doi] = (row['publisher'].strip() or 'Unspecified', float(amount) if amount is not None else None)
    return data

def units(work):
    flags = set()
    for a in work.get('authorships') or []:
        institutions = a.get('institutions') or []
        strings = ' '.join(a.get('raw_affiliation_strings') or []).lower()
        names = ' '.join(i.get('display_name','') for i in institutions).lower()
        text = strings + ' ' + names
        if 'cooper medical school' in text or re.search(r'\bcmsru\b', text):
            flags.add('CMSRU (identified affiliations)')
        if ('rowan' in text and 'osteopathic medicine' in text) or re.search(r'\b(rvsom|rowansom)\b', text):
            flags.add('RVSOM (identified affiliations)')
        if 'shreiber school' in text or ('rowan' in text and 'school of veterinary medicine' in text):
            flags.add('Veterinary medicine (identified affiliations)')
    return sorted(flags) or ['Other / school not identified']

def record(w, agreements):
    topic = w.get('primary_topic') or {}
    names = [(topic.get(k) or {}).get('display_name') or 'Unclassified' for k in ('domain','field','subfield')]
    names.append(topic.get('display_name') or 'Unclassified')
    oa = bool((w.get('open_access') or {}).get('is_oa'))
    agreement = agreements.get(doi_key(w.get('doi')))
    return [w['publication_year'], units(w), *names, oa, w.get('cited_by_count') or 0,
            agreement[0] if agreement else None, agreement[1] if agreement else None]

def collect(agreements):
    cursor = '*'
    seen = set()
    rows = []
    matched = set()
    total = None
    while cursor:
        params = {'filter': f'authorships.institutions.lineage:{ROWAN},from_publication_date:{MIN_YEAR}-01-01,to_publication_date:{dt.date.today().isoformat()}',
                  'select': 'id,doi,publication_year,authorships,primary_topic,open_access,cited_by_count',
                  'per_page':100, 'cursor':cursor}
        data = fetch('works', params)
        if total is None:
            total = data['meta']['count']
            print(f'OpenAlex reports {total:,} works to retrieve.', flush=True)
        page = data['results']
        if not page:
            break
        for w in page:
            if w['id'] in seen:
                continue
            seen.add(w['id'])
            doi = doi_key(w.get('doi'))
            if doi in agreements:
                if doi in matched:
                    # Do not count one confirmed waiver twice across duplicate DOI records.
                    rows.append(record(w, {}))
                    continue
                matched.add(doi)
            rows.append(record(w, agreements))
        next_cursor = data['meta'].get('next_cursor')
        if next_cursor == cursor:
            raise SystemExit('Repeated OpenAlex cursor; refresh stopped.')
        cursor = next_cursor
        if len(rows) % 1000 == 0:
            print(f'Retrieved {len(rows):,} works.', flush=True)
        time.sleep(.12)
    if not rows or (total and len(rows) < total * .98):
        raise SystemExit('Unexpectedly incomplete dataset; refusing to deploy.')
    return rows, len(agreements)-len(matched)

HTML = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Rowan Research Explorer</title><style>
:root{font-family:system-ui,sans-serif;color:#282326;background:#faf8f5}*{box-sizing:border-box}body{margin:0}header{background:#571c1f;color:white;padding:28px max(20px,calc((100% - 1120px)/2));border-bottom:5px solid #ffcc33}header a{color:#ffdf70}h1{margin:10px 0 4px;font-size:clamp(24px,4vw,36px)}main{max-width:1160px;margin:auto;padding:24px 20px}h2{font-size:20px}p{line-height:1.55}.filters,.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px;margin:18px 0}label,.metric{display:block;background:white;padding:14px;border:1px solid #e3dcd5;border-radius:9px}select{display:block;width:100%;margin-top:8px;padding:8px;font:inherit;border:1px solid #938980;border-radius:4px;background:white}.metric strong{display:block;font-size:25px;margin-top:8px;color:#571c1f}.muted{color:#625b55;font-size:14px}.table-wrap{overflow-x:auto;background:white;border:1px solid #e3dcd5;border-radius:9px}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:right;padding:11px;border-bottom:1px solid #eee7df}th:first-child,td:first-child{text-align:left}th{background:#f1ece6}button{font:inherit;cursor:pointer;color:#571c1f;background:white;border:1px solid #ad9189;padding:8px 12px;border-radius:5px}.bar{height:5px;background:#a67536;margin-top:5px}footer{border-top:1px solid #ddd;margin-top:28px;padding-top:10px} </style></head><body><header><a href="./">← Original research dashboard</a><h1>Rowan Research Explorer</h1><div>Scholarly output, open access and publishing agreement impact by academic discipline</div></header><main><p class="muted" id="updated"></p><div class="filters"><label>Institution / school<select id="unit"></select></label><label>From year<select id="from"></select></label><label>Through year<select id="to"></select></label><label>Domain<select id="domain"></select></label><label>Field<select id="field"></select></label><label>Subfield<select id="subfield"></select></label><label>Topic<select id="topic"></select></label><label>Group results by<select id="group"><option value="3">Field</option><option value="2">Domain</option><option value="4">Subfield</option><option value="5">Topic</option><option value="0">Year</option><option value="8">Agreement publisher (confirmed)</option></select></label></div><button id="reset">Reset filters</button><div class="metrics" id="metrics" aria-live="polite"></div><h2 id="tabletitle">Research by field</h2><div class="table-wrap"><table><thead><tr><th>Group</th><th>Works</th><th>OA %</th><th>Citations</th><th>Agreement works</th><th>Estimated APCs avoided</th></tr></thead><tbody id="table"></tbody></table></div><footer><h2>About the data</h2><p>Source: <a href="https://openalex.org/">OpenAlex</a>. Works from 2013 onward with an affiliation in Rowan University's institutional lineage. Each OpenAlex work is counted once in the university total. School views use identifiable affiliation text and may overlap or omit works; the unidentified category is not a Glassboro-only count. Topics use the primary OpenAlex classification. Works include all indexed publication types; citations are cumulative, not field-normalized.</p><p>Agreement metrics use only approved publisher-confirmed DOI records supplied to this project. Dollar values are known APC charges avoided in USD, not net institutional savings. Blank amounts are excluded from the sum; a missing agreement dataset is not evidence of zero coverage. No agreement eligibility or payments are inferred from OA status. Agreement totals cover only DOI records matched to the Rowan OpenAlex dataset.</p><p class="muted">Independent prototype. Institutional affiliation and citation data may be incomplete.</p></footer></main><script id="data" type="application/json">__DATA__</script><script>
'use strict';const data=JSON.parse(document.getElementById('data').textContent), rows=data.rows,$=id=>document.getElementById(id), fmt=n=>n.toLocaleString('en-US'),money=n=>n.toLocaleString('en-US',{style:'currency',currency:'USD',maximumFractionDigits:0}), distinct=x=>[...new Set(x)].sort((a,b)=>String(a).localeCompare(String(b)));const ids=['domain','field','subfield','topic'];const units=['Rowan University (all indexed works)','CMSRU (identified affiliations)','RVSOM (identified affiliations)','Veterinary medicine (identified affiliations)','Other / school not identified'];
function options(id,values,all=true,initial){const el=$(id),old=initial??el.value;el.replaceChildren();if(all)el.add(new Option('All',''));for(const v of values)el.add(new Option(v,v));if([...el.options].some(o=>o.value===old))el.value=old;}
options('unit',units,false,units[0]);const years=distinct(rows.map(r=>r[0]));options('from',years,false,String(years[0]));options('to',years,false,String(years.at(-1)));$('updated').textContent=`OpenAlex snapshot: ${data.updated} · ${fmt(rows.length)} unique works · ${data.agreementRecords?fmt(data.agreementRecords)+' approved agreement DOI records; '+fmt(data.unmatched)+' unmatched':'Agreement data not yet supplied'}`;
function base(r){return ($('unit').value===units[0]||r[1].includes($('unit').value))&&r[0]>=Number($('from').value)&&r[0]<=Number($('to').value)}
function stats(rs){return rs.reduce((s,r)=>{s.n++;s.oa+=Number(r[6]);s.cit+=r[7];if(r[8]!==null){s.ag++;if(r[9]!==null){s.known++;s.apc+=r[9]}}return s},{n:0,oa:0,cit:0,ag:0,known:0,apc:0})}
function node(tag,text){const el=document.createElement(tag);el.textContent=text;return el}
function render(){let rs=rows.filter(base);ids.forEach((id,i)=>{options(id,distinct(rs.map(r=>r[i+2])));if($(id).value)rs=rs.filter(r=>r[i+2]===$(id).value)});const s=stats(rs),av=data.agreementRecords>0,oa=s.n?`${(100*s.oa/s.n).toFixed(1)}%`:'—';$('metrics').replaceChildren();for(const [label,value] of [['Indexed works',fmt(s.n)],['Open access',oa],['Citations',fmt(s.cit)],['Confirmed agreement works',av?fmt(s.ag):'Not supplied'],['Estimated APCs avoided',s.known?money(s.apc):'Not available'],['Covered works with known APC',av?fmt(s.known):'Not supplied']]){const d=node('div',label);d.className='metric';d.append(node('strong',value));$('metrics').append(d)}const g=Number($('group').value),groups=new Map();for(const r of rs){if(g===8&&r[8]===null)continue;const k=r[g];if(!groups.has(k))groups.set(k,[]);groups.get(k).push(r)}const sorted=[...groups].map(([k,v])=>[k,stats(v)]).sort((a,b)=>g===0?b[0]-a[0]:b[1].n-a[1].n);$('tabletitle').textContent='Research by '+$('group').selectedOptions[0].text.toLowerCase();$('table').replaceChildren();for(const [k,t] of sorted){const tr=document.createElement('tr');for(const v of [k,fmt(t.n),(100*t.oa/t.n).toFixed(1)+'%',fmt(t.cit),av?fmt(t.ag):'—',t.known?money(t.apc):'—'])tr.append(node('td',v));$('table').append(tr)}if(!sorted.length){const tr=document.createElement('tr'),td=node('td','No matching records.');td.colSpan=6;tr.append(td);$('table').append(tr)}}
for(const id of ['unit','from','to','group',...ids])$(id).addEventListener('change',()=>{const i=ids.indexOf(id);if(i>=0)ids.slice(i+1).forEach(x=>$(x).value='');render()});$('reset').addEventListener('click',()=>{$('unit').value=units[0];$('from').value=years[0];$('to').value=years.at(-1);ids.forEach(id=>$(id).value='');$('group').value='3';render()});render();</script></body></html>'''

def main():
    agreements = read_agreements(Path('agreements.csv'))
    rows, unmatched = collect(agreements)
    payload = json.dumps({'updated':dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d UTC'), 'rows':rows,
                          'agreementRecords':len(agreements),'unmatched':unmatched}, ensure_ascii=True, separators=(',',':')).replace('<','\\u003c')
    output = Path('_site/research-explorer.html')
    output.parent.mkdir(exist_ok=True)
    output.write_text(HTML.replace('__DATA__',payload),encoding='utf-8')
    print(f'Generated explorer: {len(rows):,} unique works; {unmatched} unmatched agreement records.')

if __name__ == '__main__':
    main()
