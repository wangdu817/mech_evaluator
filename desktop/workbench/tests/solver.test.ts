import {strict as assert} from 'node:assert';
import {test} from 'node:test';
import {parseComposition,previewBlock,productionBlock,type Cell,type Matrix,type SolverDoctor} from '../src/extensions/solvers';

test('the local CLI cannot submit with discovery alone and preserves other backend choices',()=>{
  assert.match(productionBlock('chemkin_cli')??'',/HOLD.*t14_qualification_missing/);
  for(const backend of ['cantera','chemkin'] as const)assert.equal(productionBlock(backend),null);
});

test('preview requires same-install file evidence and a supported version and model',()=>{
  const present:Cell={files_present:true,env_ready:false,license_status:'unknown',qualified:false,
    production_enabled:false,missing:[],reasons:['t14_qualification_missing']};
  const report:SolverDoctor={backend:'chemkin_cli',code:'ok',reason:'read_only_discovery',source:'explicit',
    actual_version:'252',build_id:'a'.repeat(64),license_status:'unknown',
    capabilities:{ignition:present,profile:present,pfr:present,jsr:present,flame:present,burner_profile:present}};
  assert.equal(previewBlock(report,'ignition'),null);
  assert.match(previewBlock(report,'jsr')??'',/unsupported_model/);
  assert.match(previewBlock({...report,code:'version_mismatch',reason:'version_mismatch'},'ignition')??'',/version_mismatch/);
  assert.match(previewBlock({...report,code:'installation_missing',reason:'path_missing_or_unreadable',
    capabilities:{} as Matrix},'ignition')??'',/path_missing_or_unreadable/);
  assert.match(previewBlock({...report,actual_version:'251'},'ignition')??'',/unsupported_model/);
  assert.ok(previewBlock(null,'ignition'));
});

test('preview composition parses numeric input and rejects repeated species and commands',()=>{
  assert.deepEqual({...parseComposition('H2=0.25, AR=.75')},{H2:.25,AR:.75});
  for(const text of ['H2=1, H2=0','H2=','H2=1=0','H2=NaN','H2\\nEND=1','H2=1,']) {
    assert.throws(()=>parseComposition(text));
  }
});
