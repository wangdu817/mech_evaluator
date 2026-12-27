type Entry={key:string;text:string};
let rows:Entry[]=[];
self.onmessage=(event: MessageEvent<{index?:Entry[];query:string;serial:number}>)=>{
  const {index,query,serial}=event.data;
  if(index)rows=index;
  const words=query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  const ids=rows.filter(row=>words.every(word=>row.text.includes(word))).map(row=>row.key);
  self.postMessage({serial,ids});
};
