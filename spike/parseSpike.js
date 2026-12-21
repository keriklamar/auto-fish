// Run against synthetic inputs and, optionally, a real Word/JSON pair:
// node spike/parseSpike.js script.docx sequence.json
const assert = require("node:assert/strict");
const { wordsFromData, loadTranscriptFile } = require("../core/parseTranscript");
const { parseDocxFile, extractParagraphs } = require("../core/parseDocx");
const { runParse } = require("../core/analyze");

const b = (s,red=false) => ({start:100,end:102,words:[[s,red]]});
const seg = (s,start) => ({start,duration:1,words:[{text:s,start,duration:1}]});
function run(blocks,segments) {
  return runParse({blocks}, wordsFromData({segments}));
}
const intro = "Встречайте следующего гостя";
const question = "Расскажи о каллиграфии";
const red = "Вырезать весь ответ";
const doc = [b("Другой эпизод",true),b(intro),b(red,true),b(question)];
for (const shift of [0,63,6540]) {
  const r = run(doc,[seg(question,shift),seg(red,shift+1),seg(intro,shift+2)]);
  assert.deepEqual(r.cuts,[[shift+1,shift+2]]);
  assert.equal(r.stats.kept,2);
}
assert.deepEqual(run(doc,[seg("Случайная строка",100)]).cuts,[]);
assert.deepEqual(run([b("Да",true),b("Да")],[seg("Да",1)]).cuts,[]);
assert.deepEqual(run([b(intro),b("Да",true),b(question),b("Да")],
  [seg(intro,3),seg("Да",4),seg(question,5)]).cuts,[[4,5]]);
const typo=run([b(intro),b("Вырезаать весь ответ",true),b(question)],
  [seg(intro,1),seg(red,2),seg(question,3)]);
assert.deepEqual(typo.cuts,[[2,3]]);
const mixed=run([ {start:0,end:1,words:[["Прош",true],["у",false]]} ],[seg("Прошу.",17)]);
assert.equal(mixed.flagged.length,1);
assert.deepEqual(mixed.cuts,[]);
const list = ["Убрать","я","вычеркнуть"];
const partial=run([{start:30,end:31,words:list.map((w,i)=>[w,i!==1])}],
  [{start:1,duration:0.12,words:list.map((text,i)=>({text,start:1+i/25,duration:0.04}))}]);
assert.deepEqual(partial.cuts,[[1,1.04],[1.08,1.12]]);
for (const color of ["red","white","yellow","none","darkRed"]) {
  const xml='<w:document><w:body><w:p><w:r><w:rPr><w:highlight w:val="'+color+'"/></w:rPr><w:t>Test</w:t></w:r></w:p></w:body></w:document>';
  assert.equal(extractParagraphs(xml)[0].runs[0].highlight,color==="red");
}
const overlay = run([b(red,true), b(question)],[seg(red,5),seg(question,5.8)]);
assert.deepEqual(overlay.cuts,[[5,5.8]]);
assert.equal(overlay.flagged.length,1);
console.log("Word / JSON: offsets, order, repeated lines, colours, mixed words, one-frame gaps and overlap OK");
if (process.argv[2]) {
  parseDocxFile(process.argv[2],25).then(d=>{
    const words=loadTranscriptFile(process.argv[3]);
    const r=runParse(d,words);
    console.log(r.stats, r.flagged.slice(0,5).map(f=>f.red_text));
    assert(r.stats.matched>0);
    for(const [i,[start,end]] of r.cuts.entries()){
      assert(start>=0 && start<end);
      if(i)assert(start>r.cuts[i-1][1]);
    }
    const moved=words.map(w=>({...w,start:w.start+123,end:w.end+123,
      segmentStart:w.segmentStart+123,segmentEnd:w.segmentEnd+123}));
    assert.deepEqual(runParse(d,moved).cuts.map(c=>c.map(x=>Math.round(x*25)-3075)),
      r.cuts.map(c=>c.map(x=>Math.round(x*25))));
  }).catch(e=>{console.error(e);process.exitCode=1;});
}
{
  const {parseDocxParas}=require("../core/parseDocx");
  const paragraphs=[["Начинаем беседу с семьёй",false],
    ["Я приехала с мамой и со своим учителем",true],
    ["Каллиграфия. Слушай, как маму зовут?",true],
    ["Соня, расскажи, как всё началось",false]];
  const script=parseDocxParas(paragraphs.map(([text,highlight])=>({text,runs:[{text,highlight}]})));
  const transcript=[seg(paragraphs[0][0],100),seg("Я приехала с мамой из со своим учителем",101),
    seg("Каллиграфии. Слушай, как маму зовут?",102),seg(paragraphs[3][0],103)];
  assert.deepEqual(run(script.blocks,transcript).cuts,[[101,103]]);
  const inserted=seg("Лишний материал вне сценария для ручной проверки",102);
  const expanded=run(script.blocks,[transcript[0],seg(paragraphs[1][0],101),inserted,
    seg(paragraphs[2][0],103),seg(paragraphs[3][0],104)]);
  assert.deepEqual(expanded.cuts,[[101,102],[103,104]]);
  assert(expanded.flagged.some(f=>f.start===102));
  const split=run(script.blocks,[transcript[0],seg("Я приехала с мамой",101),
    seg("и со своим учителем",102),seg(paragraphs[2][0],103),seg(paragraphs[3][0],104)]);
  assert.deepEqual(split.cuts,[[101,104]]);
}
{
  const a="Сегодня открываем нашу рубрику", z="А теперь переходим к следующей теме";
  const middle="Вопросы из зала действительно так там детективы стоят недорого";
  const full=[b(a),b("Несколько вопросов из зала",true),
    b("действительно так там детективы и все остальное",true),b(z)];
  const result=run(full,[seg(a,0),seg(middle,1),seg(z,2)]);
  assert(result.stats.matched>=2);
  assert.deepEqual(run([b(a),b(z)],[seg(a,0),seg(middle,1),seg(z,2)]).cuts,[]);
}
