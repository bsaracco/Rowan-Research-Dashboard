"""Generate a public research explorer. No API key or raw author data is published."""
import csv
import datetime as dt
import json
import os
import re
import time
import unicodedata
from html import escape
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.parse import urlencode
from urllib.error import HTTPError, URLError
from decimal import Decimal, InvalidOperation
from collections import defaultdict
from statistics import mean

ROWAN = 'I44265643'
COOPER = 'I4210157085'
CMSRU = 'I4210089330'
COOPER_HOSPITAL = 'I2800704349'
VIRTUA = 'I4210148970'
COOPER_LABEL = 'Cooper Norcross Health (all indexed works)'
ROOTS = [(ROWAN,'Rowan University (all indexed works)'), (COOPER,COOPER_LABEL), (VIRTUA,'Virtua Health (all indexed works)'), (COOPER_HOSPITAL,COOPER_LABEL)]
COMBINED = 'Rowan + Cooper (combined, deduplicated)'
ALL = 'Rowan + Cooper + Virtua (deduplicated)'
MIN_YEAR = 2013
AGREEMENT_START_YEAR = 2024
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

def issn_key(value):
    return re.sub(r"[\s-]", "", str(value or "")).upper()

def title_key(value):
    text = unicodedata.normalize('NFKD', str(value or '')).casefold()
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r'&', ' and ', text)
    text = re.sub(r'[^a-z0-9]+', ' ', text).strip()
    return re.sub(r'^the ', '', text)


def price_usd(raw):
    try:
        price = Decimal(str(raw))
        return float(price) if price.is_finite() and 0 <= price < Decimal('1000000') else None
    except (InvalidOperation, ValueError, TypeError):
        return None


def read_journals(path):
    index = defaultdict(list)
    if not path.exists():
        return index
    with path.open(encoding='utf-8-sig', newline='') as f:
        reader = csv.DictReader(f)
        if not {'issn','publisher'}.issubset(reader.fieldnames or []):
            raise SystemExit('eligible_journals.csv requires issn,publisher headers')
        for n,row in enumerate(reader,2):
            kind = (row.get('match_type') or 'issn').strip().lower()
            publisher = (row['publisher'] or '').strip()
            prefix = (row.get('doi_prefix') or '').strip().lower()
            title = title_key(row.get('journal_title'))
            try:
                start = int(row.get('start_year') or AGREEMENT_START_YEAR)
                end = int(row.get('end_year') or 9999)
            except ValueError:
                raise SystemExit(f'Invalid year in eligible_journals.csv row {n}') from None
            statuses = set((row.get('oa_status') or 'hybrid|gold').lower().replace(' ', '').split('|'))
            key = {'issn':issn_key(row['issn']), 'title':title, 'prefix':prefix}.get(kind)
            if not key or not publisher or start > end or not statuses <= {'gold','hybrid'} or (kind=='issn' and not re.fullmatch(r'[0-9]{7}[0-9X]',key)):
                raise SystemExit(f'Invalid eligible journal row {n}; check identifier, publisher, years and OA status')
            index[(kind,key)].append((publisher,start,end,statuses,prefix,price_usd(row.get('apc_2026_usd'))))
    return index

def institution_ids(authorship):
    ids = set()
    for i in authorship.get('institutions') or []:
        ids.update(str(x).rsplit('/',1)[-1] for x in ([i.get('id')] + (i.get('lineage') or [])) if x)
    return ids

def candidate(w, journals):
    year = w['publication_year']
    oa = w.get('open_access') or {}
    status = oa.get('oa_status')
    if year < AGREEMENT_START_YEAR or status not in ('gold','hybrid') or not oa.get('is_oa'):
        return None
    if w.get('type') not in ('article','review'):
        return None
    if not any(a.get('is_corresponding') is True and institution_ids(a) & {ROWAN,COOPER,CMSRU,COOPER_HOSPITAL}
               for a in w.get('authorships') or []):
        return None
    source = (w.get('primary_location') or {}).get('source') or {}
    if source.get('type') != 'journal':
        return None
    keys = {issn_key(x) for x in (source.get('issn') or []) + [source.get('issn_l')] if x}
    title = title_key(source.get('display_name'))
    doi = doi_key(w.get('doi'))
    prefix = doi.split('/',1)[0]+'/' if '/' in doi else ''
    if title == 'collective intelligence' and prefix in ('10.1145/','10.1177/'):
        return None
    # Title matches also require the DOI prefix from the publisher list.
    # For the three broad publisher rules require a matching DOI prefix.
    eligible = []
    for kind, key in [('issn',k) for k in keys]+[('title',title),('prefix',prefix)]:
        for p,start,end,statuses,required_prefix,listed_price in journals.get((kind,key),[]):
            if not (start <= year <= end and status in statuses):
                continue
            if required_prefix and not doi.startswith(required_prefix):
                continue
            # Avoid treating third-party SCOAP3-funded titles as agreement savings.
            if title in SCOAP_TITLES:
                continue
            eligible.append((p,listed_price))
    publishers = {p for p,_ in eligible}
    if len(publishers) != 1:
        return None
    amount = price_usd((w.get('apc_list') or {}).get('value_usd'))
    if amount is None:
        prices = {v for _,v in eligible if v is not None}
        if len(prices)==1:
            amount = prices.pop()
    journal = issn_key(source.get('issn_l')) or source.get('id') or (sorted(keys)[0] if keys else title)
    return next(iter(publishers)), amount, journal, status

# Conservative exclusion from this financial proof of concept. SCOAP3 is a
# separate consortium; title-only matching cannot verify its funded articles.
SCOAP_TITLES = {title_key(t) for t in (
    'Acta Physica Polonica B','Advances in High Energy Physics','Chinese Physics C',
    'European Physical Journal C','Journal of High Energy Physics','Nuclear Physics B',
    'Physics Letters B','Physical Review C','Physical Review D','Physical Review Letters',
    'Progress of Theoretical and Experimental Physics')}

SCHOOL_PATTERNS = {
    'CMSRU (identified affiliations)': r'cooper medical school|\bcmsru\b',
    'RVSOM (identified affiliations)': r'school of osteopathic medicine|\b(?:rvsom|rowansom)\b',
    'Veterinary medicine (identified affiliations)': r'shreiber school|school of veterinary medicine',
    'Virtua Health College of Medicine & Life Sciences': r'virtua health college of medicine',
    'Translational Biomedical Engineering & Sciences': r'school of translational biomedical engineering',
    'Nursing & Health Professions': r'(?:school|college) of nursing (?:and|&) health professions|salva school of nursing',
    'Graduate School of Biomedical Sciences': r'graduate school of biomedical sciences|\browan.gsbs\b',
    'College of Engineering': r'henry m\.? rowan college of engineering|rowan college of engineering|college of engineering',
    'College of Science & Mathematics': r'college of science (?:and|&) mathematics',
    'Rohrer College of Business': r'rohrer college of business',
    'College of Education': r'college of education',
    'Ric Edelman College (identified affiliations)': r'ric edelman college|college of communication (?:and|&) creative arts|college of humanities (?:and|&) social sciences',
    'College of Performing Arts': r'college of performing arts',
    'School of Earth & Environment': r'school of earth (?:and|&) environment',
    'University Libraries': r'rowan university libraries|rowan university library|campbell library|cmsru library|rowan.virtua som library',
}

def units(work):
    flags = set()
    has_rowan = False
    has_school = False
    for a in work.get('authorships') or []:
        ids = institution_ids(a)
        if CMSRU in ids:
            flags.add('CMSRU (identified affiliations)')
            has_school = True
        if COOPER_HOSPITAL in ids:
            flags.add(COOPER_LABEL)
        # Restrict school matching to affiliation strings that explicitly name Rowan
        # or its distinctive school name. Avoid assigning an external coauthor's college.
        for raw in a.get('raw_affiliation_strings') or []:
            text = raw.lower()
            if not re.search(r'\browan\b|cooper medical school|\bcmsru\b|\brvsom\b|\browansom\b', text):
                continue
            has_rowan = True
            for label, pattern in SCHOOL_PATTERNS.items():
                if re.search(pattern,text):
                    flags.add(label)
                    has_school = True
        has_rowan |= bool(ids & {ROWAN,CMSRU})
    if has_rowan and not has_school:
        flags.add('Rowan / school not identified')
    return sorted(flags)

def record(w, match, membership):
    topic = w.get('primary_topic') or {}
    names = [(topic.get(k) or {}).get('display_name') or 'Unclassified' for k in ('domain','field','subfield')]
    names.append(topic.get('display_name') or 'Unclassified')
    oa = bool((w.get('open_access') or {}).get('is_oa'))
    return [w['publication_year'], sorted(set(units(w)) | set(membership)), *names, oa, w.get('cited_by_count') or 0,
            *(match if match else (None,None,None,None))]

def collect(journals):
    # Separate retrievals preserve the original Rowan scope and include Cooper-only works.
    # Merge overlapping records by OpenAlex work ID before calculating any totals.
    rows = {}
    for inst,label in ROOTS:
        cursor = '*'
        seen = set()
        total = None
        while cursor:
            params = {'filter': f'authorships.institutions.lineage:{inst},from_publication_date:{MIN_YEAR}-01-01,to_publication_date:{dt.date.today().isoformat()}',
                      'select': 'id,doi,publication_year,authorships,primary_topic,open_access,cited_by_count,primary_location,apc_list,type',
                      'per_page':100, 'cursor':cursor}
            data = fetch('works', params)
            if total is None:
                total = data['meta']['count']
                print(f'{label}: {total:,} works reported.', flush=True)
            page = data['results']
            if not page:
                break
            for w in page:
                wid = w['id']
                if wid in seen:
                    continue
                seen.add(wid)
                if wid in rows:
                    rows[wid][0][1] = sorted(set(rows[wid][0][1]) | {label})
                else:
                    match = candidate(w, journals)
                    rows[wid] = (record(w, match, [label]), doi_key(w.get('doi')) or wid)
            nxt = data['meta'].get('next_cursor')
            if nxt == cursor:
                raise SystemExit('Repeated OpenAlex cursor; refresh stopped.')
            cursor = nxt
            time.sleep(.12)
        if not seen or (total and len(seen) < total * .98):
            raise SystemExit('Unexpectedly incomplete dataset; refusing to deploy.')
    # Do not double-count a matched DOI in the combined agreement estimate.
    matched = set()
    for row,key in rows.values():
        if row[8] is not None:
            if key in matched:
                row[8:12] = [None,None,None,None]
            else:
                matched.add(key)
    return estimate_missing_apcs([row for row,key in rows.values()])


def estimate_missing_apcs(rows):
    """Impute once across the whole snapshot; filtering never changes an estimate.
    Index 9: observed or imputed USD value; 10: journal; 11: OA model.
    Use only observed nonnegative prices, never recursively reuse estimates.
    """
    by_journal, by_publisher, by_model = defaultdict(list), defaultdict(list), defaultdict(list)
    for r in rows:
        if r[8] is not None and r[9] is not None:
            by_journal[(r[10],r[11])].append(r[9])
            by_publisher[(r[8],r[11])].append(r[9])
            by_model[r[11]].append(r[9])
    for r in rows:
        if r[8] is None or r[9] is not None:
            continue
        values = (by_journal[(r[10],r[11])] or by_publisher[(r[8],r[11])] or by_model[r[11]])
        if values:
            r[9] = round(mean(values), 2)
    return rows

HTML = r'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Rowan Research Explorer</title><style>
:root{font-family:system-ui,sans-serif;color:#282326;background:#faf8f5}*{box-sizing:border-box}body{margin:0}header{background:#57150B;color:white;padding:28px max(20px,calc((100% - 1120px)/2));border-bottom:5px solid #FFCC00}header a{color:#ffdf70}h1{margin:10px 0 4px;font-size:clamp(24px,4vw,36px)}main{max-width:1160px;margin:auto;padding:24px 20px}h2{font-size:20px}p{line-height:1.55}.filters,.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:12px;margin:18px 0}label,.metric{display:block;background:white;padding:14px;border:1px solid #e3dcd5;border-radius:9px}select{display:block;width:100%;margin-top:8px;padding:8px;font:inherit;border:1px solid #938980;border-radius:4px;background:white}.metric strong{display:block;font-size:25px;margin-top:8px;color:#57150B}.muted{color:#625b55;font-size:14px}.table-wrap{overflow-x:auto;background:white;border:1px solid #e3dcd5;border-radius:9px}table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:right;padding:11px;border-bottom:1px solid #eee7df}th:first-child,td:first-child{text-align:left}th{background:#f1ece6}button{font:inherit;cursor:pointer;color:#57150B;background:white;border:1px solid #ad9189;padding:8px 12px;border-radius:5px}.bar{height:5px;background:#a67536;margin-top:5px}.panel{background:white;border:1px solid #e3dcd5;border-radius:9px;padding:18px;margin:20px 0}.trendrow{display:grid;grid-template-columns:80px 1fr 85px;align-items:center;gap:12px;margin:8px 0;font-size:14px}.track{height:18px;background:#f1ece6;border-radius:4px;overflow:hidden}.fill{height:100%;background:#795044}.era{background:#b58a39}.summary{display:flex;flex-wrap:wrap;gap:18px;margin:12px 0}.summary>div{flex:1;min-width:180px}.summary strong{display:block;color:#57150B;font-size:23px}.section-note{font-size:13px;color:#625b55}[hidden]{display:none!important}.impact-hero{background:#57150B;border-radius:8px;color:white;text-align:center;padding:26px 16px}.impact-hero h2{margin:0;font-size:clamp(18px,3vw,23px)}.impact-hero .amount{display:block;color:#FFCC00;font-size:clamp(35px,7vw,66px);font-weight:750;line-height:1.15;margin:14px 0 5px;font-variant-numeric:tabular-nums}.impact-hero p{margin:4px 0}.impact-stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;text-align:center;margin:18px 0}.impact-stats strong{display:block;font-size:26px;color:#57150B}.impact-stats span{font-size:14px;color:#625b55}.impact-panel .trendrow{grid-template-columns:55px minmax(30px,1fr) minmax(85px,auto)}details{margin:14px 0}summary{cursor:pointer;font-weight:600}footer{border-top:1px solid #ddd;margin-top:28px;padding-top:10px} .brand-logo{display:block;max-width:min(240px,100%);height:auto;max-height:80px;object-fit:contain;object-position:left center;margin-bottom:12px} </style></head><body><header>__LOGO__<a href="./">← Original research dashboard</a><h1>Rowan Research Explorer</h1><div>Scholarly output, open access and publishing agreement impact by academic discipline · Independent prototype</div></header><main><p class="muted" id="updated"></p><div class="filters"><label>Institution / school<select id="unit"></select></label><label>From year<select id="from"></select></label><label>Through year<select id="to"></select></label><label>Domain<select id="domain"></select></label><label>Field<select id="field"></select></label><label>Subfield<select id="subfield"></select></label><label>Topic<select id="topic"></select></label><label>Agreement publisher<select id="publisher"></select></label><label>Group results by<select id="group"><option value="3">Field</option><option value="2">Domain</option><option value="4">Subfield</option><option value="5">Topic</option><option value="0">Year</option><option value="8">Agreement publisher (estimated)</option></select></label></div><button id="reset">Reset filters</button><div class="metrics" id="metrics" aria-live="polite"></div><section class="panel impact-panel" id="agreement-panel" hidden><div class="impact-hero"><h2>Open Access Publishing Agreement Impact</h2><p id="impact-period">Rowan &amp; Cooper research since 2024</p><strong id="impact-amount" class="amount" aria-live="polite"></strong><p>Estimated potential APC costs avoided</p></div><div class="impact-stats"><div><strong id="impact-articles"></strong><span>Potentially supported articles</span></div><div><strong id="impact-journals"></strong><span>Journals represented</span></div></div><h3>Estimated savings by year</h3><div id="apc-trend"></div><p class="section-note">Estimates use eligible journal lists, corresponding-author affiliations, open access status and published or average APC prices. Agreement participation is not verified; figures are not net institutional savings.</p><p id="unpriced-note" class="section-note" hidden></p><p class="section-note"><a href="#methodology" id="methodology-link">View methodology</a> · Figures reflect the selected filters.</p></section><p id="agreement-note" class="muted" hidden>Publishing agreement impact reporting (2024 onward) will appear when covered journal lists are supplied.</p><section class="panel"><h2>Open access over time</h2><p class="muted">Annual share of indexed works published openly or otherwise available open access. Gold bars identify the agreement reporting era (2024 onward).</p><div class="summary" id="era-summary"></div><div id="oa-trend"></div><p class="section-note">Comparison is descriptive, not a causal estimate of agreement impact. The current publication year is incomplete. All figures follow the filters above.</p></section><h2 id="tabletitle">Research by field</h2><div class="table-wrap"><table><thead><tr><th>Group</th><th>Works</th><th>OA %</th><th>Citations</th><th class="agreement-only">Potentially supported works</th><th class="agreement-only">Estimated potential APC costs avoided</th></tr></thead><tbody id="table"></tbody></table></div><footer><h2>About the data</h2><p>Source: <a href="https://openalex.org/">OpenAlex</a>. Works from 2013 onward in the Rowan, Cooper or Virtua institutional lineages. The combined views deduplicate OpenAlex work IDs. Rowan, Cooper and Virtua views include each respective institutional lineage, including indexed children. The Cooper Norcross Health view combines the Cooper parent and Cooper University Hospital records without counting the same OpenAlex work twice. The Rowan + Cooper view excludes Virtua-only works; the all-institutions view includes them. Virtua-only corresponding authors are not eligible for the agreement estimate. School views use explicit Rowan-linked affiliation text or available OpenAlex identifiers and may overlap or omit works; the unidentified category is not a Glassboro-only count. Topics use the primary OpenAlex classification. Works include all indexed publication types; citations are cumulative, not field-normalized.</p><details id="methodology"><summary>Publishing agreement impact methodology</summary><p>Agreement impact reporting begins in publication year 2024, reflecting the start of meaningful article activity rather than the contractual start date of every agreement. Earlier works are excluded from agreement metrics. Estimates require a corresponding author matched to Rowan or Cooper (including CMSRU and Cooper University Hospital), a matching journal ISSN, or a normalized journal title and publisher DOI prefix, or a publisher-wide DOI prefix rule, a matching publication year and Gold or Hybrid OA status, and an OpenAlex article or review type. Green and Bronze OA are excluded; no APC savings are assigned to explicitly zero-price articles. Gold records without prices may include no-fee journals. APC values use OpenAlex list prices in USD, including explicit zero-dollar prices, then supplied 2026 publisher list prices where available. The latter may differ from historical prices. For missing prices, the mean of observed prices is used in this order: same journal and OA model; same agreement publisher and OA model; all potentially supported articles with the same OA model. Means are calculated once across the full snapshot, not recalculated by filters. If no comparable observed price exists, the publication is counted but no dollar value is assigned. Estimated amounts represent potential author publishing charges avoided, not verified payments or net institutional savings. Journal rows without dates are assumed covered since 2024 for this prototype. Publication year is a proxy for acceptance date. Current title lists are applied retrospectively where historical lists were unavailable. Conference proceedings, SCOAP³ titles and ambiguous multi-publisher matches are excluded from financial estimates. Some Springer Gold titles could not be verified and are excluded. Caps, actual payment source, publisher-specific author and article eligibility, discounts and historical title-list changes are not verified. Amounts are gross potential APC list-price value, not confirmed waivers; caps are not applied and partial coverage may overstate value. This may overestimate or underestimate actual coverage. School and partner views may overlap; affiliation views include all work authors, not just corresponding authors. A Virtua collaboration can therefore appear in a filtered agreement result only if a Rowan or Cooper corresponding author qualifies. Future utilization reports can verify these estimates.</p></details><p class="muted">Independent prototype. Institutional affiliation and citation data may be incomplete.</p></footer></main><script id="data" type="application/json">__DATA__</script><script>
'use strict';const data=JSON.parse(document.getElementById('data').textContent), rows=data.rows,$=id=>document.getElementById(id), fmt=n=>n.toLocaleString('en-US'),money=n=>n.toLocaleString('en-US',{style:'currency',currency:'USD',maximumFractionDigits:0}), distinct=x=>[...new Set(x)].sort((a,b)=>String(a).localeCompare(String(b)));const ids=['domain','field','subfield','topic'];const units=data.units;const allUnit=data.allUnit;const coreRoots=data.coreRoots;
function options(id,values,all=true,initial){const el=$(id),old=initial??el.value;el.replaceChildren();if(all)el.add(new Option('All',''));for(const v of values)el.add(new Option(v,v));if([...el.options].some(o=>o.value===old))el.value=old;}
options('unit',units,false,units[0]);const years=distinct(rows.map(r=>r[0]));options('from',years,false,String(years[0]));options('to',years,false,String(years.at(-1)));$('updated').textContent=`OpenAlex snapshot: ${data.updated} · ${fmt(rows.length)} unique works across all included institutions · ${data.journalISSNs?'Publishing agreement estimates available':'Covered journal lists forthcoming'}`;
function base(r){return ($('unit').value===allUnit||($('unit').value===units[0]?coreRoots.some(v=>r[1].includes(v)):r[1].includes($('unit').value)))&&r[0]>=Number($('from').value)&&r[0]<=Number($('to').value)}
function stats(rs){return rs.reduce((s,r)=>{s.n++;s.oa+=Number(r[6]);s.cit+=r[7];if(r[8]!==null){s.ag++;if(r[9]!==null){s.known++;s.apc+=r[9]}}return s},{n:0,oa:0,cit:0,ag:0,known:0,apc:0})}
function node(tag,text){const el=document.createElement(tag);el.textContent=text;return el}
const startYear=data.agreementStartYear;
const available=data.journalISSNs>0;options('publisher',distinct(rows.map(r=>r[8]).filter(Boolean)));$('publisher').closest('label').hidden=!available;
if(!available) $('group').querySelector('option[value="8"]').remove();
function metric(parent,label,value){const d=node('div',label);d.className='metric';d.append(node('strong',value));parent.append(d)}
function ratio(s){return s.n?`${(100*s.oa/s.n).toFixed(1)}%`:'—'}
function trend(parent,items,max,format){parent.replaceChildren();for(const item of items){const line=node('div','');line.className='trendrow';line.append(node('span',String(item.year)));const track=node('div','');track.className='track';const fill=node('div','');fill.className='fill'+(item.year>=startYear?' era':'');fill.style.width=`${item.value===null?0:Math.max(0,100*item.value/(max||1))}%`;track.append(fill);line.append(track,node('span',item.value===null?'—':format(item.value)));parent.append(line)}if(!items.length)parent.append(node('p','No matching records.'))}
function render(){
 let rs=rows.filter(base);if($('publisher').value)rs=rs.filter(r=>r[8]===$('publisher').value);ids.forEach((id,i)=>{options(id,distinct(rs.map(r=>r[i+2])));if($(id).value)rs=rs.filter(r=>r[i+2]===$(id).value)});
 const s=stats(rs),av=available&&Number($('to').value)>=startYear;
 $('metrics').replaceChildren();for(const [label,value] of [['Indexed works',fmt(s.n)],['Open access',ratio(s)],['Citations',fmt(s.cit)]])metric($('metrics'),label,value);
 const byYear=new Map();for(const r of rs){if(!byYear.has(r[0]))byYear.set(r[0],[]);byYear.get(r[0]).push(r)}
 const annual=[...byYear].sort((a,b)=>a[0]-b[0]).map(([year,v])=>({year,...stats(v)}));
 $('era-summary').replaceChildren();for(const [label,v] of [['Historical baseline (through 2023)',rs.filter(r=>r[0]<startYear)],['Agreement reporting era (2024 onward)',rs.filter(r=>r[0]>=startYear)]]){const t=stats(v),d=node('div',label);d.append(node('strong',ratio(t)),node('span',`${fmt(t.n)} indexed works`));$('era-summary').append(d)}
 trend($('oa-trend'),annual.map(t=>({year:t.year,value:100*t.oa/t.n})),100,v=>v.toFixed(1)+'%');
 $('agreement-note').hidden=available;$('agreement-panel').hidden=!av;
 document.querySelectorAll('.agreement-only').forEach(el=>el.hidden=!av);
 if(av){const matches=rs.filter(r=>r[8]!==null);$('impact-amount').textContent=s.known?money(s.apc):(s.ag?'Not available':'$0');$('impact-articles').textContent=fmt(s.ag);$('impact-journals').textContent=fmt(new Set(matches.map(r=>r[10]).filter(Boolean)).size);const from=Math.max(startYear,Number($('from').value)),to=Number($('to').value);$('impact-period').textContent=`${$('unit').value===units[0]?'Rowan & Cooper research':$('unit').value} · ${from===to?from:from+'–'+to}`;const a=annual.filter(t=>t.year>=startYear);trend($('apc-trend'),a.map(t=>({year:t.year,value:t.known?t.apc:(t.ag?null:0)})),Math.max(1,...a.map(t=>t.apc)),money);$('unpriced-note').hidden=s.ag===s.known;$('unpriced-note').textContent=`${fmt(s.ag-s.known)} potentially supported articles lack comparable APC prices and are not included in the financial total.`}

 if(!av&&$('group').value==='8')$('group').value='3';const g=Number($('group').value),groups=new Map();for(const r of rs){if(g===8&&r[8]===null)continue;const k=r[g];if(!groups.has(k))groups.set(k,[]);groups.get(k).push(r)}
 const sorted=[...groups].map(([k,v])=>[k,stats(v)]).sort((a,b)=>g===0?b[0]-a[0]:b[1].n-a[1].n);$('tabletitle').textContent='Research by '+$('group').selectedOptions[0].text.toLowerCase();$('table').replaceChildren();for(const [k,t] of sorted){const tr=document.createElement('tr');for(const v of [k,fmt(t.n),ratio(t),fmt(t.cit),fmt(t.ag),t.known?money(t.apc):'—'].slice(0,av?6:4))tr.append(node('td',v));$('table').append(tr)}if(!sorted.length){const tr=document.createElement('tr'),td=node('td','No matching records.');td.colSpan=av?6:4;tr.append(td);$('table').append(tr)}
}
for(const id of ['unit','from','to','group','publisher',...ids])$(id).addEventListener('change',()=>{const i=ids.indexOf(id);if(i>=0)ids.slice(i+1).forEach(x=>$(x).value='');render()});$('reset').addEventListener('click',()=>{$('unit').value=units[0];$('from').value=years[0];$('to').value=years.at(-1);ids.forEach(id=>$(id).value='');$('group').value='3';$('publisher').value='';render()});$('methodology-link').addEventListener('click',()=>{$('methodology').open=true});render();if(location.hash==='#methodology')$('methodology').open=true;</script></body></html>'''

# The upstream HTML was not available for inspection. Use exact visible labels
# and only hide the smallest matching metric container; do not delete nodes.
HOMEPAGE_CLEANUP = r'''<script id="rowan-cleanup">
(()=>{
const text=e=>(e.textContent||'').trim().replace(/\s+/g,' ').toUpperCase();
const exact=label=>[...document.querySelectorAll('body *')].filter(e=>e.children.length===0&&text(e)===label&&!['SCRIPT','STYLE'].includes(e.tagName));
function hideMetric(label){for(const e of exact(label)){let target=null;for(let card=e.parentElement,i=0;card&&i<6;card=card.parentElement,i++){const t=text(card);if(t.length>150)break;const tail=t.slice(label.length).trim();if(t.startsWith(label)&&/^[\s$0-9,.-]+(?:\s*CALCULATE APCS)?$/.test(tail))target=card;else if(target)break;}if(target)target.style.setProperty('display','none','important');}}
function cleanup(){
 for(const e of exact('LOGO')){let target=e;for(let parent=e.parentElement,i=0;parent&&i<3;parent=parent.parentElement,i++){const b=parent.getBoundingClientRect();if(text(parent)!=='LOGO'||b.width>160||b.height>120)break;target=parent;}const b=target.getBoundingClientRect();if(b.width<=160&&b.height<=120)target.style.setProperty('display','none','important');}
 hideMetric('RETRACTIONS');hideMetric('EST. APC SUM');
}
if(document.readyState==='loading')document.addEventListener('DOMContentLoaded',cleanup);else cleanup();
window.addEventListener('load',cleanup);setTimeout(cleanup,1000);setTimeout(cleanup,5000);
})();</script>'''


def link_explorer(rows, journals):
    homepage = Path('_site/index.html')
    if not homepage.exists():
        print('Homepage not found; explorer remains directly accessible.')
        return
    html = homepage.read_text(encoding='utf-8')
    if 'id="rowan-explorer-link"' in html:
        return
    logo = logo_markup()
    matches = [r for r in rows if r[8] is not None]
    priced = [r for r in matches if r[9] is not None]
    amount = f'${sum(r[9] for r in priced):,.0f}' if priced else ('Not available' if matches else '$0')
    impact = ('<section style="background:#fff8df;border-bottom:1px solid #e8d399;text-align:center;padding:15px 20px;font:15px system-ui;color:#57150B">'
              '<a href="./research-explorer.html#agreement-panel" style="color:#57150B;text-decoration:none">'
              f'<strong style="display:block;font-size:clamp(28px,4vw,42px)">{escape(amount)}</strong>'
              'Estimated potential APC costs avoided since 2024 &middot; '
              f'{len(matches):,} potentially supported articles</a>'
              '<small style="display:block;margin-top:4px">All included institutions combined; modeled list-price value, not verified savings. Agreement caps not applied. '
              '<a href="./research-explorer.html#methodology">Methodology</a></small></section>') if journals else ''
    nav = ('<nav id="rowan-explorer-link" aria-label="Research explorer" '
           'style="background:#57150B;padding:10px 20px;display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:12px;position:relative;z-index:10">' + (logo or '') +
           '<span style="color:white;font:600 15px system-ui">Rowan Research Dashboard &middot; Independent prototype</span>'
           '<a href="./research-explorer.html" style="color:#ffdf70;font:600 15px system-ui,sans-serif;'
           'text-decoration:underline">Explore research by academic discipline &rarr;</a></nav>')
    html, count = re.subn(r"<body\b[^>]*>", lambda m: m.group(0) + nav + impact, html, count=1, flags=re.I)
    if count:
        html = re.sub(r'</body\s*>', lambda m:HOMEPAGE_CLEANUP+m.group(0),html,count=1,flags=re.I)
        homepage.write_text(html, encoding='utf-8')
        print('Added research explorer link and homepage cleanup to deployed homepage.')
    else:
        print('Could not locate homepage body; explorer remains directly accessible.')


def logo_markup():
    # Use only a locally uploaded, approved web logo (light/reversed for dark brown).
    # A plain-text header remains usable if the asset has not yet been provided.
    for ext in ('svg','png','webp'):
        path = Path('_site/assets/rowan-logo.' + ext)
        if path.is_file():
            return ('<img class="brand-logo" src="./assets/rowan-logo.' + ext +
                    '" alt="Rowan University Libraries" style="display:block;max-width:min(240px,100%);max-height:80px;width:auto;height:auto">')
    return ''

def main():
    journals = read_journals(Path('eligible_journals.csv'))
    rows = collect(journals)
    payload = json.dumps({'updated':dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d UTC'), 'rows':rows,
                          'journalISSNs':sum(map(len,journals.values())),'agreementStartYear':AGREEMENT_START_YEAR,
                          'units':[COMBINED, ALL, *dict.fromkeys(label for _,label in ROOTS), *SCHOOL_PATTERNS, 'Rowan / school not identified'],
                          'allUnit':ALL,'coreRoots':[label for _,label in ROOTS[:2]]}, ensure_ascii=True, separators=(',',':')).replace('<','\\u003c')
    output = Path('_site/research-explorer.html')
    output.parent.mkdir(exist_ok=True)
    output.write_text(HTML.replace('__LOGO__',logo_markup()).replace('__DATA__',payload),encoding='utf-8')
    link_explorer(rows, journals)
    Path('_site/eligible_journals.csv').unlink(missing_ok=True)
    print(f'Generated explorer: {len(rows):,} unique works; {sum(r[8] is not None for r in rows):,} potential agreement matches.')

if __name__ == '__main__':
    main()
