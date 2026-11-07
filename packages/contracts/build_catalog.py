"""Generate sensor_catalog.json (canonical source of truth for the 10 sensors).

Status rule (non-overlapping, evaluated in this order):
  1. value < critical_below or value > critical_above -> critical
  2. value < normal_min or value > normal_max          -> warning
  3. otherwise                                         -> normal
Bounds normal_min/normal_max are inclusive; critical bounds are exclusive.
"""
import json, pathlib

# type: (label, unit, scope, period_s, valid_min, valid_max, normal_min, normal_max, crit_below, crit_above, aliases)
S = [
 ('temperature','Nhiệt độ không khí','°C','zone',5,-40,80,15,35,10,40,[]),
 ('humidity','Độ ẩm không khí','%','zone',5,0,100,40,80,30,90,[]),
 ('light','Cường độ ánh sáng','lux','zone',5,0,65535,200,10000,50,None,[]),
 ('soil_moisture','Độ ẩm đất','%','zone',10,0,100,30,80,20,90,['moisture','soil']),
 ('co2','Nồng độ CO2','ppm','zone',10,0,5000,350,1500,250,2500,[]),
 ('soil_temperature','Nhiệt độ đất','°C','zone',30,-55,125,15,30,10,35,[]),
 ('soil_ph','Độ pH đất','pH','zone',60,0,14,5.5,7.5,5.0,8.0,[]),
 ('soil_ec','Độ dẫn điện đất','mS/cm','zone',60,0,20,0.8,3.0,0.5,4.0,[]),
 ('water_level','Mực nước bồn chứa','%','greenhouse',10,0,100,30,None,15,None,[]),
 ('water_flow','Lưu lượng nước tưới','L/min','zone',2,0,30,None,None,None,None,[]),
]
sensors = []
for t,l,u,sc,p,vmin,vmax,nmin,nmax,cb,ca,al in S:
    d = {'sensor_type':t,'label':l,'unit':u,'scope':sc,'period_s':p,
         'valid_range':{'min':vmin,'max':vmax},
         'stale_after_s':max(3*p,15),'aliases':al,
         'status_rule':{'type':'static','normal_min':nmin,'normal_max':nmax,
                        'critical_below':cb,'critical_above':ca}}
    if t=='light':
        d['status_rule']['active_hours_local']={'start':'07:00','end':'17:00'}
        d['status_rule']['outside_active_hours']='normal'
    if t=='water_flow':
        d['status_rule']={'type':'pump_state_cross_rule','pump_off_leak_above':0.5,
                          'pump_on_no_flow_below':0.5,'pump_on_no_flow_after_s':30}
    sensors.append(d)
cat = {'catalog_version':'1.0.0',
       'topology':{'greenhouses':3,'zones_per_greenhouse':4,'streams':111,
                   'greenhouse_scope_key':'_greenhouse'},
       'sensors':sensors}
out = pathlib.Path(__file__).parent/'sensor_catalog.json'
out.write_text(json.dumps(cat,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
