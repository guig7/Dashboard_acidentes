'use strict';

// Testes da interface com o executor nativo do Node, sem dependências externas.
// tests/test_frontend.py os inclui na suíte principal do projeto.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const SOURCE = fs.readFileSync(path.join(__dirname, '..', '..', 'static', 'script.js'), 'utf8');

class FakeElement {
    constructor(id = '') {
        Object.assign(this, {
            id, value: '', textContent: '', hidden: false, disabled: false, readOnly: false,
            attributes: {}, children: [], dataset: {}, listeners: {}, style: {},
        });
        this.tagName = /evolucao|heatmap|ranking/.test(id) ? 'CANVAS' : 'DIV';
        this.classList = { toggle() {} };
    }

    get parentElement() { return this.parent ??= new FakeElement(); }
    get text() { return [this.textContent, ...this.children.map((child) => child.text)].join(' ').trim(); }
    addEventListener(type, listener) { this.listeners[type] = listener; }
    append(...children) { this.children.push(...children); }
    appendChild(child) { this.children.push(child); }
    click() { this.listeners.click(); }
    closest() { return this.parentElement; }
    contains() { return false; }
    getAttribute(name) { return this.attributes[name] ?? null; }
    getContext() { return { createLinearGradient: () => ({ addColorStop() {} }) }; }
    removeAttribute(name) { if (name === 'style') this.style = {}; else delete this.attributes[name]; }
    replaceChildren(...children) { this.children = children; }
    setAttribute(name, value) { this.attributes[name] = String(value); }
}

// Página mínima: cada teste responde às requisições na ordem que quiser.
function loadScript({ withChart = true } = {}) {
    const elements = new Map();
    const frames = new Map();
    const charts = new Map();
    const requests = [];
    let lastFrame = 0;
    const element = (id) => {
        if (!elements.has(id)) elements.set(id, new FakeElement(id));
        return elements.get(id);
    };
    class Chart {
        static defaults = { font: {} };
        static getChart(canvas) { return charts.get(canvas.id); }
        constructor(canvas, config) { Object.assign(this, { canvas, config }); charts.set(canvas.id, this); }
        destroy() { charts.delete(this.canvas.id); }
    }
    const context = vm.createContext({
        AbortController, URL, URLSearchParams,
        ...(withChart ? { Chart } : {}),
        cancelAnimationFrame: (id) => frames.delete(id),
        clearTimeout() {},
        console: { error() {} },
        document: {
            addEventListener() {},
            createElement: () => new FakeElement(),
            getElementById: element,
            querySelector: () => null,
            querySelectorAll: () => [],
        },
        fetch: (url) => new Promise((resolve, reject) => {
            requests.push({ url: String(url), resolve, reject });
        }),
        requestAnimationFrame(callback) {
            frames.set(++lastFrame, callback);
            return lastFrame;
        },
        setTimeout() {},
        location: { origin: 'https://painel.test' },
        matchMedia: () => ({ matches: false }),
    });
    context.window = context;
    vm.runInContext(SOURCE, context);

    const settle = () => new Promise(setImmediate);
    const take = (part) => {
        const index = requests.findIndex(({ url }) => url.includes(part));
        assert.notEqual(index, -1, `nenhuma requisição pendente para ${part}`);
        return requests.splice(index, 1)[0];
    };
    return {
        charts,
        context,
        element,
        run: (code) => vm.runInContext(code, context),
        async answer(part, payload, status = 200) {
            take(part).resolve({ ok: status < 400, status, json: async () => payload });
            await settle();
        },
        async disconnect(part) {
            take(part).reject(new TypeError('Failed to fetch'));
            await settle();
        },
        finishAnimations() {
            for (let now = 0; frames.size; now += 1000) {
                const pending = [...frames.values()];
                frames.clear();
                pending.forEach((callback) => callback(now));
            }
        },
    };
}

const stats = (total) => ({ total_acidentes: total, total_mortos: total, total_feridos: total });

test('a troca rápida de filtro não deixa o total anterior na tela', async () => {
    const page = loadScript();
    page.context.carregarTudo();
    await page.answer('/api/stats_gerais', stats(43635));
    page.element('filter-uf').value = 'AC';
    page.context.carregarTudo();
    await page.answer('/api/stats_gerais?uf=AC', stats(19));
    page.finishAnimations();
    assert.equal(page.element('total_mortos').textContent, '19');
});

test('uma resposta atrasada de outro filtro é descartada', async () => {
    const page = loadScript();
    const causes = (name) => ({ labels: [name], data: [1], mortos: [1], taxa_severidade: [1.5] });
    page.element('filter-ano').value = '2020';
    page.context.carregarTudo();
    page.element('filter-ano').value = '2024';
    page.context.carregarTudo();
    await page.answer('/api/stats_gerais?ano=2024', stats(60365));
    await page.answer('/api/causas?ano=2024', causes('Causa de 2024'));
    await page.answer('/api/stats_gerais?ano=2020', stats(63585));
    await page.answer('/api/causas?ano=2020', causes('Causa de 2020'));
    page.finishAnimations();
    assert.equal(page.element('total_acidentes').textContent, '60.365');
    assert.equal(page.element('causasTabelaBody').text, 'Causa de 2024 1 1 1,5%');
});

test('uma falha apaga os números do filtro anterior e oferece nova tentativa', async () => {
    const page = loadScript();
    const yearly = { labels: [2017, 2018], data: [10, 20] };
    page.element('dashboard-notice').hidden = true;
    page.context.carregarTudo();
    await page.answer('/api/stats_gerais', stats(547347));
    await page.answer('/api/acidentes_por_ano', yearly);
    assert.ok(page.charts.has('evolucaoAcidentes'));
    assert.equal(page.element('dashboard-notice').hidden, true);

    page.element('filter-ano').value = '2022';
    page.context.carregarTudo();
    await page.answer('/api/stats_gerais?ano=2022', { erro: 'Falha' }, 503);
    await page.answer('/api/acidentes_por_ano?ano=2022', { erro: 'Falha' }, 503);
    page.finishAnimations();
    assert.equal(page.element('total_acidentes').textContent, '—');
    assert.ok(!page.charts.has('evolucaoAcidentes'));
    assert.equal(page.element('dashboard-notice').hidden, false);
});

test('um erro ao paginar mantém a página atual e permite tentar de novo', async () => {
    const page = loadScript();
    const records = (number) => ({
        registros: [{ municipio: `Página ${number}` }], pagina: number, total_paginas: 9, total_registros: 450,
    });
    const next = page.element('records-next');
    page.context.ligarPaginacao('records', page.run('recordsPager'), page.context.carregarRegistros);
    page.context.carregarRegistros();
    await page.answer('/api/registros?pagina=1', records(1));
    next.click();
    assert.equal(next.getAttribute('aria-disabled'), 'true');
    await page.answer('/api/registros?pagina=2', { erro: 'Base indisponível.' }, 503);

    assert.equal(page.element('records-status').textContent, 'A página 2 não carregou. Base indisponível.');
    assert.equal(page.element('records-page-status').textContent, 'Página 1 de 9');
    assert.match(page.element('records-table-body').text, /Página 1/);
    assert.equal(next.getAttribute('aria-disabled'), 'false');
    next.click();
    await page.answer('/api/registros?pagina=2', records(2));
    assert.equal(page.element('records-page-status').textContent, 'Página 2 de 9');
});

test('uma falha de rede aparece em português', async () => {
    const page = loadScript();
    page.context.carregarDistribuicao();
    await page.disconnect('/api/distribuicao');
    assert.match(page.element('distribution-status').textContent, /conectar ao servidor/);
});

test('uma recusa do analista não é anunciada como análise concluída', async () => {
    const page = loadScript();
    const question = page.element('analyst-question');
    page.run('analystEnabled = true');
    question.value = 'Quantos acidentes haverá amanhã?';
    page.context.enviarPerguntaAnalista({ preventDefault() {} });
    assert.equal(question.readOnly, true);
    assert.equal(question.disabled, false, 'desativar o campo tiraria o foco do teclado');
    await page.answer('/api/analista/perguntar', {
        status: 'recusada', resposta: 'Não prevê.', consultas: [], consulta: null, fonte: 'PRF',
    });
    assert.match(page.element('analyst-status').textContent, /não respondem/);
    assert.equal(page.element('analyst-answer').textContent, 'Não prevê.');
    assert.equal(question.readOnly, false);
});

test('sem a biblioteca de gráficos o restante do painel funciona', async () => {
    const page = loadScript({ withChart: false });
    page.context.carregarTudo();
    await page.answer('/api/stats_gerais', stats(7));
    await page.answer('/api/mortos_por_ano', { labels: [2017], data: [7] });
    page.finishAnimations();
    assert.equal(page.element('total_mortos').textContent, '7');
    assert.equal(page.element('evolucaoMortos').parentElement.dataset.load, 'error');
});

test('os eixos e o ranking não distorcem os valores', async () => {
    const page = loadScript();
    page.context.carregarTudo();
    await page.answer('/api/acidentes_por_ano', { labels: [2017, 2018], data: [1933, 1530] });
    await page.answer('/api/ranking_estados', { labels: ['RR', 'PI'], taxa_severidade: [25.23, 20.1] });
    const { callback } = page.charts.get('evolucaoAcidentes').config.options.scales.y.ticks;
    assert.deepEqual([900, 1500, 1600, 20000].map(callback), ['900', '1,5k', '1,6k', '20k']);
    const { x } = page.charts.get('rankingEstados').config.options.scales;
    assert.deepEqual([x.max, x.suggestedMax], [undefined, 25]);
});

test('a variação da severidade é informada em pontos percentuais', async () => {
    const page = loadScript();
    page.context.carregarTudo();
    await page.answer('/api/taxa_severidade', { taxa_atual: 10.66, taxa_anterior: 10.19, variacao: 0.47 });
    assert.equal(page.element('kpi_severidade').textContent, '10,66%');
    assert.match(page.element('kpi_comparativo').textContent, /0,47 p\.p\./);
    page.context.carregarTudo();
    await page.answer('/api/taxa_severidade', { taxa_atual: 7.97, taxa_anterior: 0, variacao: 0 });
    assert.deepEqual(Object.keys(page.element('kpi_comparativo').style), []);
});

test('datas da origem têm o mês antes do dia', () => {
    const { formatRecordDate } = loadScript().context;
    // 08/03/2017 foi uma quarta-feira, como registrado; 03/08/2017 foi quinta-feira.
    assert.equal(formatRecordDate('03/08/2017'), '08/03/2017');
    assert.equal(formatRecordDate('1/14/23'), '14/01/2023');
});

test('datas sem ambiguidade são mantidas', () => {
    const { formatRecordDate } = loadScript().context;
    assert.equal(formatRecordDate('2017-03-08'), '08/03/2017');
    assert.equal(formatRecordDate('23/01/2017'), '23/01/2017');
    assert.equal(formatRecordDate('13/13/2017'), '13/13/2017');
    assert.equal(formatRecordDate('02/30/2017'), '02/30/2017');
    assert.equal(formatRecordDate(null), '—');
});
