'use strict';

// Testes da interface com o executor nativo do Node, sem dependências externas.
// tests/test_frontend.py os inclui na suíte principal do projeto.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'script.js'), 'utf8');

function loadScript() {
    const context = vm.createContext({
        Chart: { defaults: { font: {} } },
        console,
        document: { addEventListener() {} },
    });
    vm.runInContext(SOURCE, context);
    return context;
}

test('datas da origem têm o mês antes do dia', () => {
    const { formatRecordDate } = loadScript();
    // 08/03/2017 foi uma quarta-feira, como registrado; 03/08/2017 foi quinta-feira.
    assert.equal(formatRecordDate('03/08/2017'), '08/03/2017');
    assert.equal(formatRecordDate('1/14/23'), '14/01/2023');
});

test('datas sem ambiguidade são mantidas', () => {
    const { formatRecordDate } = loadScript();
    assert.equal(formatRecordDate('2017-03-08'), '08/03/2017');
    assert.equal(formatRecordDate('23/01/2017'), '23/01/2017');
    assert.equal(formatRecordDate('13/13/2017'), '13/13/2017');
    assert.equal(formatRecordDate('02/30/2017'), '02/30/2017');
    assert.equal(formatRecordDate(null), '—');
});
