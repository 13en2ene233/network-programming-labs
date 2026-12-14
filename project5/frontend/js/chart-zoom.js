// All four charts zoom their category axis, leaving counts unchanged.
export function zoomOptions(kind,count){
 const vertical=(kind==='skills'||kind==='categories');
 const axis=vertical?{yAxisIndex:0}:{xAxisIndex:0};
 const range={startValue:0,endValue:Math.max(0,(kind==='cities'||kind==='regions')?Math.min(19,count-1):count-1)};
 return [
  {type:'slider',...axis,...range,filterMode:'filter',show:count>1,showDataShadow:false,borderColor:'#c9c7be',fillerColor:'rgba(36,122,173,.12)',textStyle:{color:'#596064'},...(vertical?{right:0,top:18,bottom:30,width:14}:{bottom:4,height:18,left:58,right:24})},
  {type:'inside',...axis,...range,filterMode:'filter',zoomOnMouseWheel:'ctrl',moveOnMouseWheel:false,moveOnMouseMove:true,preventDefaultMouseMove:true}
 ];
}
export function visibleRange(names,zoom){
 if(!names.length)return [];
 const index=(value,percent)=>{
  const raw=typeof value==='number'?value:typeof value==='string'?names.indexOf(value):Math.round((percent??0)*(names.length-1)/100);
  return Math.max(0,Math.min(names.length-1,raw));
 };
 const a=index(zoom.startValue,zoom.start),b=index(zoom.endValue,zoom.end??100);
 return [names[Math.min(a,b)],names[Math.max(a,b)]];
}
