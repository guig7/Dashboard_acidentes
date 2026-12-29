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
    constructor(id = '', tag) {
        Object.assign(this, {
            id, value: '', textContent: '', hidden: false, disabled: false, readOnly: false,
            attributes: {}, children: [], dataset: {}, listeners: {}, style: {},
        });
        this.tagName = tag?.toUpperCase() ?? (/evolucao|heatmap|ranking/.test(id) ? 'CANVAS' : 'DIV');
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

// Dublê do Leaflet: registra camadas, canvas criados e mudanças de enquadramento.
function fakeLeaflet() {
    const calls = { canvas: 0, fitBounds: 0, geoJSON: 0 };
    class Layer {
        layers = [];
        listeners = {};
        wasOnMap = false;
        addLayer(layer) { this.layers.push(layer); }
        addTo(target) { target.addLayer(this); return this; }
        bindPopup(content) { this.popup = content; return this; }
        bindTooltip() {}
        bringToBack() {}
        clearLayers() { this.layers = []; }
        eachLayer(callback) { this.layers.forEach(callback); }
        getBounds() { return { isValid: () => true }; }
        on(type, listener) { this.listeners[type] = listener; }
        setLatLngs(points) {
            // leaflet.heat usa o mapa ao redesenhar, mesmo depois de sair dele.
            if (this.wasOnMap && !map.hasLayer(this)) throw new TypeError("reading '_animating'");
            this.points = points;
        }
    }
    const onMap = new Set();
    const map = {
        addLayer(layer) { layer.wasOnMap = true; onMap.add(layer); },
        attributionControl: { addAttribution() {}, setPrefix() {} },
        createPane: () => ({ style: {} }),
        dragging: { disable() {}, enable() {} },
        fitBounds() { calls.fitBounds += 1; },
        getPane: () => ({ style: {} }),
        getZoom: () => 4,
        hasLayer: (layer) => onMap.has(layer),
        on() {},
        removeLayer(layer) { onMap.delete(layer); },
    };
    const L = {
        canvas() { calls.canvas += 1; return {}; },
        circleMarker: () => new Layer(),
        control: { zoom: () => new Layer() },
        geoJSON({ features }, { onEachFeature } = {}) {
            calls.geoJSON += 1;
            const group = new Layer();
            features.forEach((feature) => {
                const layer = new Layer();
                onEachFeature?.(feature, layer);
                group.addLayer(layer);
            });
            return group;
        },
        heatLayer: () => new Layer(),
        latLngBounds: () => ({ extend() {}, isValid: () => false }),
        layerGroup: () => new Layer(),
        map: () => map,
        popup: () => ({ setContent: (content) => content }),
    };
    return { L, calls };
}

// Página mínima: cada teste responde às requisições na ordem que quiser.
function loadScript({ withChart = true, L } = {}) {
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
        Option: function Option(text, value) { return Object.assign(new FakeElement(), { textContent: text, value }); },
        ...(withChart ? { Chart } : {}),
        ...(L ? { L } : {}),
        cancelAnimationFrame: (id) => frames.delete(id),
        clearTimeout() {},
        console: { error() {} },
        document: {
            addEventListener() {},
            createElement: (tag) => new FakeElement('', tag),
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
        navigator: { maxTouchPoints: 0 },
        setTimeout() {},
        location: { origin: 'https://painel.test' },
        matchMedia: () => ({ matches: false }),
    });
    context.window = context;
    context.addEventListener = () => {};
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
        async answerAll(payloads) {
            requests.splice(0).forEach(({ url, resolve }) => {
                const part = Object.keys(payloads).find((key) => url.includes(key));
                resolve({ ok: true, status: 200, json: async () => payloads[part] });
            });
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
    const page = loadScript(fakeLeaflet());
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

test('os gráficos descrevem os valores para o leitor de tela', async () => {
    const page = loadScript(fakeLeaflet());
    const label = (id) => page.element(id).getAttribute('aria-label');
    page.context.carregarTudo();
    await page.answer('/api/acidentes_por_ano', { labels: [2017, 2018], data: [89567, 69333] });
    await page.answer('/api/ranking_estados', { labels: ['MA', 'PA'], taxa_severidade: [19.35, 16.4] });
    assert.equal(label('evolucaoAcidentes'), 'Acidentes por ano. 2017: 89.567; 2018: 69.333.');
    assert.equal(label('rankingEstados'), 'Taxa de severidade por UF. MA: 19,35%; PA: 16,40%.');
    page.context.carregarTudo();
    await page.answer('/api/acidentes_por_ano', { erro: 'Falha' }, 503);
    assert.match(label('evolucaoAcidentes'), /sem dados/);
});

test('a comparação identifica cada linha e as tabelas usam separador de milhar', async () => {
    const page = loadScript();
    page.element('compare-mode').value = 'states';
    page.element('compare-uf-a').value = 'MG';
    page.element('compare-uf-b').value = 'SP';
    page.context.carregarComparacao();
    await page.answer('uf=MG', stats(72148));
    await page.answer('uf=SP', stats(36424));
    const [header, value] = page.element('comparison-results').children[0].children;
    assert.deepEqual([header.tagName, header.scope, header.text], ['TH', 'row', 'Acidentes']);
    assert.deepEqual([value.tagName, value.text], ['TD', '72.148']);

    page.context.carregarDistribuicao();
    await page.answer('/api/distribuicao', {
        resultado: [{ valor: 2017, acidentes: 89567 }], pagina: 1, total_paginas: 1, total_categorias: 1,
    });
    assert.match(page.element('distribution-table-body').text, /^2017 89\.567/);
});

const accident = {
    latitude: -20, longitude: -44, uf: 'MG', municipio: 'BETIM', data: '2023-03-08', horario: '10:00',
    causa_acidente: 'Chuva', classificacao_acidente: 'Com Vítimas Fatais', mortos: 1, feridos: 0,
};
const mapData = {
    '/api/mapa': [accident, accident],
    '/api/stats_gerais': stats(8376),
    'all.geojson': { features: [] },
    'brazil.geojson': { features: [] },
    'states.geojson': { features: [] },
};

async function updateMap(page, filters = {}) {
    page.element('filter-ano').value = filters.ano ?? '';
    page.element('filter-uf').value = filters.uf ?? '';
    const update = page.context.carregarMapa();
    await page.answerAll(mapData);
    await update;
    return page.element('map-status').textContent;
}

test('o mapa continua atualizando depois de usar e sair do modo Calor', async () => {
    const page = loadScript(fakeLeaflet());
    await updateMap(page);
    page.context.setAccidentMode('heat');
    page.context.setAccidentMode('points');
    assert.match(await updateMap(page, { ano: '2022' }), /^Mapa filtrado para 2022/);
    page.context.setAccidentMode('heat');
    assert.equal(page.run('accidentHeatLayer.points.length'), 2);
});

test('trocar o filtro não acumula canvas nem desfaz o zoom ao mudar só o ano', async () => {
    const { L, calls } = fakeLeaflet();
    const page = loadScript({ L });
    await updateMap(page);
    await updateMap(page, { uf: 'MG' });
    await updateMap(page, { uf: 'SP' });
    assert.equal(calls.canvas, 1);
    const before = { ...calls };
    await updateMap(page, { uf: 'SP', ano: '2023' });
    assert.deepEqual(calls, before);
    await updateMap(page, { ano: '2023' });
    assert.ok(calls.fitBounds > before.fitBounds);
});

test('o status do mapa informa a amostra e o total do recorte', async () => {
    const page = loadScript(fakeLeaflet());
    assert.match(
        await updateMap(page, { uf: 'MG', ano: '2020' }),
        /^Mapa filtrado para MG · 2020: 2 de 8\.376 acidentes exibidos \(amostra\)\./,
    );
});

test('sem a lista de rodovias, o clique não afirma que a BR não tem acidentes', async () => {
    const page = loadScript(fakeLeaflet());
    const notice = page.element('dashboard-notice');
    const road = { properties: { br: '116', uf: 'MG' } };
    const click = () => page.run('roadLayer').layers[0].listeners.click();
    page.context.carregarTudo();
    await page.answer('manifest.json', { erro: 'Falha' }, 503);
    await page.answer('accident_manifest.json', ['116']);
    assert.equal(notice.hidden, false);
    await page.answerAll({ ...mapData, 'all.geojson': { features: [road] } });
    click();
    assert.match(page.element('map-status').textContent, /lista de rodovias não carregou/);

    page.context.carregarTudo();
    await page.answer('/data/roads/manifest.json', [{ br: '116' }]);
    assert.equal(page.element('filter-br').children[1].textContent, 'BR-116');
    assert.equal(notice.hidden, true);
    await page.answerAll(mapData);
    click();
    assert.equal(page.element('filter-br').value, '116');
});

test('o popup escapa os textos da base e mostra o km com vírgula', () => {
    const { montarPopupAcidente } = loadScript().context;
    const popup = montarPopupAcidente({ ...accident, municipio: '<img src=x>', km: 7.5 }, '116');
    assert.ok(!popup.includes('<img'));
    assert.match(popup, /BR-116 · KM 7,5</);
    assert.match(popup, /08\/03\/2023 às 10:00/);
    assert.match(montarPopupAcidente({ ...accident, km: null }, '116'), /KM —/);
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
