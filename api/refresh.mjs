import { timingSafeEqual } from 'node:crypto';
import { gzipSync, gunzipSync } from 'node:zlib';
import { fileURLToPath } from 'node:url';
import { get, put } from '@vercel/blob';
import { fromUrl } from 'geotiff';
import proj4 from 'proj4';

const bounds = [65.47,44.815,65.56,44.875];
const side = 165;
const assetPath = 'observations/latest.json.gz';
const pc = 'https://planetarycomputer.microsoft.com';
const earth = 'https://earth-search.aws.element84.com/v1';
const weatherFields = ['temperature_2m','relative_humidity_2m','wind_speed_10m','shortwave_radiation'];
const baselineDate = '2025-07-22';

async function json(url, values) {
  const address = new URL(url);
  for (const [name,value] of Object.entries(values || {})) address.searchParams.set(name,value);
  const response = await fetch(address,{signal:AbortSignal.timeout(25000)});
  if (!response.ok) throw new Error(`Source ${address.hostname} returned ${response.status}`);
  return response.json();
}

function sceneDate(item) { return item.properties.datetime.slice(0,10); }
function cloud(item) { return item.properties['eo:cloud_cover'] ?? 100; }

async function search(api,collection,range) {
  const catalog = await json(`${api}/search`,{
    collections:collection,bbox:bounds.join(','),datetime:range,limit:100,
  });
  return catalog.features.filter(item=>cloud(item)<28 && item.bbox &&
    item.bbox[0]<=bounds[0] && item.bbox[1]<=bounds[1] &&
    item.bbox[2]>=bounds[2] && item.bbox[3]>=bounds[3]);
}

function recentWarmSeason(today) {
  const available = new Date(today.getTime()-8*86400000).toISOString().slice(0,10);
  const year = Number(available.slice(0,4)) - (available.slice(5) < '06-01' ? 1 : 0);
  return `${year}-06-01T00:00:00Z/${available < `${year}-09-15` ? available : `${year}-09-15`}T23:59:59Z`;
}

async function readBand(item,key,signature='') {
  const asset = item.assets[key];
  const tiff = await fromUrl(asset.href + signature,{allowFullFile:false,cacheSize:64});
  const image = await tiff.getImage();
  const epsg = image.getGeoKeys().ProjectedCSTypeGeoKey;
  if (!(epsg >= 32601 && epsg <= 32660)) throw new Error('Unexpected projection for Kyzylorda');
  const projection = proj4('WGS84',`+proj=utm +zone=${epsg-32600} +datum=WGS84 +units=m`);
  const [ox,oy] = image.getOrigin();
  const [sx,sy] = image.getResolution();
  let left=Infinity, top=Infinity, right=-Infinity, bottom=-Infinity;
  const slots=[];
  for (let row=0;row<side;row++) {
    for (let col=0;col<side;col++) {
      const lon=bounds[0]+(bounds[2]-bounds[0])*(col+.5)/side;
      const lat=bounds[3]-(bounds[3]-bounds[1])*(row+.5)/side;
      const [x,y]=projection.forward([lon,lat]);
      const px=Math.floor((x-ox)/sx), py=Math.floor((y-oy)/sy);
      slots.push([px,py]);
      left=Math.min(left,px); top=Math.min(top,py); right=Math.max(right,px+1); bottom=Math.max(bottom,py+1);
    }
  }
  if (left<0 || top<0 || right>image.getWidth() || bottom>image.getHeight()) {
    throw new Error('Scene does not fully cover Kyzylorda');
  }
  const [raster]=await image.readRasters({window:[left,top,right,bottom],samples:[0]});
  return slots.map(([x,y])=>raster[(y-top)*(right-left)+x-left]);
}

function scale(item,key,dn) {
  const meta=item.assets[key]['raster:bands'][0];
  return dn*(meta.scale ?? 1)+(meta.offset ?? 0);
}

function grid(values) {
  return Array.from({length:side},(_,index)=>values.slice(index*side,(index+1)*side));
}

function metadata(item,resolution) {
  return {id:item.id,date:item.properties.datetime,cloud:cloud(item),resolution};
}

async function collectWeather(date) {
  const response=await json('https://archive-api.open-meteo.com/v1/archive',{
    latitude:44.845,longitude:65.515,start_date:date,end_date:date,
    hourly:weatherFields.join(','),timezone:'Asia/Qyzylorda',models:'era5',
  });
  const hour=12;
  const pairs=weatherFields.map(field=>[field,response.hourly[field][hour]]);
  if (pairs.some(([,value])=>!Number.isFinite(value))) throw new Error('ERA5 has not arrived for this scene');
  return {time:response.hourly.time[hour],...Object.fromEntries(pairs)};
}

async function build(sentinel,landsat) {
  const asset=new URL(landsat.assets.lwir11.href);
  const account=asset.hostname.split('.')[0], container=asset.pathname.split('/')[1];
  const {token}=await json(`${pc}/api/sas/v1/token/${account}/${container}`);
  const [red,nir,scl,thermal,qa,weather]=await Promise.all([
    readBand(sentinel,'red'),readBand(sentinel,'nir'),readBand(sentinel,'scl'),
    readBand(landsat,'lwir11','?'+token),readBand(landsat,'qa_pixel','?'+token),
    collectWeather(sceneDate(landsat)),
  ]);
  const rounded=value=>Math.round(value*1000)/1000;
  const ndvi=red.map((raw,index)=>{
    const r=scale(sentinel,'red',raw), n=scale(sentinel,'nir',nir[index]);
    return raw && nir[index] && [4,5,6].includes(scl[index]) && n+r>.015
      ? rounded(Math.max(-1,Math.min(1,(n-r)/(n+r)))) : null;
  });
  const lst=thermal.map((raw,index)=>raw && (qa[index]&63)===0
    ? rounded(scale(landsat,'lwir11',raw)-273.15) : null);
  if ([ndvi,lst].some(values=>values.filter(value=>value!==null).length/values.length<.70)) {
    throw new Error('AOI cloud mask leaves less than 70% valid coverage');
  }
  return {bounds,ndvi:grid(ndvi),lst:grid(lst),weather,
          sentinel:metadata(sentinel,10),landsat:{...metadata(landsat,100),product_grid:30}};
}

export async function latestSnapshot(today,previousDate) {
  const range=recentWarmSeason(today);
  const [sentinels,landsats]=await Promise.all([
    search(earth,'sentinel-2-l2a',range),search(`${pc}/api/stac/v1`,'landsat-c2-l2',range),
  ]);
  const candidates=landsats.filter(item=>item.assets.lwir11 && item.assets.qa_pixel && sceneDate(item)>previousDate)
    .sort((a,b)=>sceneDate(b).localeCompare(sceneDate(a)));
  let lastError;
  for (const landsat of candidates.slice(0,4)) {
    const gap=item=>Math.abs(Date.parse(item.properties.datetime)-Date.parse(landsat.properties.datetime));
    const match=sentinels.filter(item=>item.assets.red && item.assets.nir && item.assets.scl && gap(item)<=10*86400000)
      .sort((a,b)=>gap(a)-gap(b) || cloud(a)-cloud(b));
    for (const sentinel of match.slice(0,2)) {
      try { return await build(sentinel,landsat); }
      catch (error) { lastError=error; }
    }
  }
  if (lastError) throw lastError;
  return null;
}

function authorized(header) {
  if (!process.env.CRON_SECRET) return false;
  const expected=Buffer.from(`Bearer ${process.env.CRON_SECRET}`);
  const actual=Buffer.from(header || '');
  return actual.length===expected.length && timingSafeEqual(actual,expected);
}

export default async function refresh(req,res) {
  if (req.method!=='GET') return res.status(405).end();
  if (!authorized(req.headers.authorization)) return res.status(401).end();
  try {
    const old=await get(assetPath,{access:'private',useCache:false});
    const prior=old?.statusCode===200
      ? JSON.parse(gunzipSync(Buffer.from(await new Response(old.stream).arrayBuffer()))).landsat.date.slice(0,10)
      : baselineDate;
    const snapshot=await latestSnapshot(new Date(),prior);
    if (!snapshot) return res.status(200).json({status:'unchanged',date:prior});
    await put(assetPath,gzipSync(JSON.stringify(snapshot)),{access:'private',allowOverwrite:true,
      contentType:'application/gzip',cacheControlMaxAge:60});
    return res.status(200).json({status:'updated',sentinel:snapshot.sentinel.id,landsat:snapshot.landsat.id});
  } catch (error) {
    console.error('QalaTwin observation refresh failed:', error.name);
    return res.status(502).json({status:'snapshot_preserved'});
  }
}

if (process.argv[1] && fileURLToPath(import.meta.url)===process.argv[1] && process.argv[2]) {
  const { writeFile }=await import('node:fs/promises');
  const result=await latestSnapshot(new Date(),baselineDate);
  if (result) {
    await writeFile(process.argv[2],gzipSync(JSON.stringify(result)));
    console.log(result.sentinel.id,result.landsat.id);
  }
}
