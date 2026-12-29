// ─── CHART.JS GLOBAL DEFAULTS ────────────────────────────────────────────────
// Sem a biblioteca (CDN fora do ar), só os gráficos falham; o resto do painel continua.
if (typeof Chart !== 'undefined') {
    Chart.defaults.color = '#6b7280';
    Chart.defaults.locale = 'pt-BR';
    Chart.defaults.font.family = "'Space Mono', monospace";
    Chart.defaults.font.size = 11;
}

const colors = {
    accent:          '#00c8ff',
    accentSecondary: '#0066cc',
    hazard:          '#ff4040',
    warning:         '#FF6B35',
    positive:        '#00FF87',
    gridLines:       'rgba(255, 255, 255, 0.04)',
    tooltipBg:       'rgba(6, 12, 24, 0.95)',
};

let map                = null;
let mobileMapDraggingEnabled = false;
let accidentPointsLayer = null;
let accidentPointsRenderer = null;
let accidentHeatLayer = null;
let accidentMode = 'points';
let roadLayer           = null;
let roadGlowLayer       = null;
const MAX_ROAD_ACCIDENT_POINTS = 5000;
let countryLayer        = null;
let stateLayer           = null;
let roadGeometries      = new Map();
let roadAccidents       = new Map();
let availableRoads      = new Set();
let mapLoadSequence     = 0;
let dashboardLoadSequence = 0;
let filterReloadTimer   = null;
let renderedMapFilterState = null;
let analystEnabled = false;
let analystBusy = false;
let comparisonLoadSequence = 0;
let comparisonReloadTimer = null;
const ANALYST_SUGGESTION_GROUPS = [
    [
        'Quantos acidentes foram registrados em cada ano, de 2017 a 2024?',
        'Quais foram as cinco causas registradas mais frequentes no Brasil entre 2017 e 2024?',
        'Qual estado registrou mais acidentes em 2023?',
        'Em MG, quantos acidentes ocorreram na BR-116 em 2023?',
        'Quais condições meteorológicas aparecem com mais frequência nos acidentes de 2024?',
    ],
    [
        'Quantas mortes foram registradas em cada ano no Rio Grande do Sul, de 2017 a 2024?',
        'Quais são os cinco municípios de MG com mais acidentes em 2023?',
        'Compare o total de acidentes e mortes em MG e SP em 2022.',
        'Qual fase do dia teve mais acidentes registrados em 2024?',
        'Quais foram os três tipos de acidente mais registrados no Brasil em 2022?',
    ],
    [
        'Quais são os cinco estados com mais mortes registradas em 2023?',
        'Em 2021, quais causas registradas tiveram mais acidentes no Paraná?',
        'Qual BR teve mais acidentes registrados em Minas Gerais em 2023?',
        'Como mudou o número de acidentes em MG entre 2017 e 2024?',
        'Quais condições meteorológicas tiveram mais acidentes registrados em 2022?',
    ],
];
const distributionPager = { page: 1, total: 0, sequence: 0 };
const recordsPager = { page: 1, total: 0, sequence: 0 };
const valueAnimations = new Map();
const reducedMotion = window.matchMedia('(prefers-reduced-motion: reduce)');
const ANALYST_STATUS_MESSAGES = {
    respondida: ['ready', 'Análise concluída. Confira as consultas, os dados e a fonte abaixo.'],
    esclarecimento: ['clarification', 'Preciso de um critério para continuar a análise.'],
    recusada: ['clarification', 'Os dados do painel não respondem a essa pergunta. Veja o motivo abaixo.'],
};
const RECORD_FIELD_LABELS = {
    id: 'ID',
    data_inversa: 'Data',
    dia_semana: 'Dia da semana',
    horario: 'Horário',
    uf: 'UF',
    br: 'BR',
    km: 'Quilômetro',
    municipio: 'Município',
    causa_acidente: 'Causa registrada',
    tipo_acidente: 'Tipo de acidente',
    classificacao_acidente: 'Classificação do acidente',
    fase_dia: 'Fase do dia',
    sentido_via: 'Sentido da via',
    condicao_metereologica: 'Condição meteorológica',
    tipo_pista: 'Tipo de pista',
    tracado_via: 'Traçado da via',
    uso_solo: 'Uso do solo',
    pessoas: 'Pessoas',
    mortos: 'Mortos',
    feridos_leves: 'Feridos leves',
    feridos_graves: 'Feridos graves',
    ilesos: 'Ilesos',
    ignorados: 'Ignorados',
    feridos: 'Feridos',
    veiculos: 'Veículos',
    latitude: 'Latitude',
    longitude: 'Longitude',
    regional: 'Regional',
    delegacia: 'Delegacia',
    uop: 'Unidade operacional'
};
const UF_IBGE_CODES = {
    AC: '12', AL: '27', AP: '16', AM: '13', BA: '29', CE: '23', DF: '53', ES: '32', GO: '52',
    MA: '21', MT: '51', MS: '50', MG: '31', PA: '15', PB: '25', PR: '41', PE: '26', PI: '22',
    RJ: '33', RN: '24', RS: '43', RO: '11', RR: '14', SC: '42', SP: '35', SE: '28', TO: '17'
};

// ─── URL HELPERS ──────────────────────────────────────────────────────────────
function getUrlComFiltros(basePath, filters = null) {
    const ano = filters?.ano ?? document.getElementById('filter-ano').value;
    const uf  = filters?.uf ?? document.getElementById('filter-uf').value;
    const params = new URLSearchParams();
    if (ano) params.append('ano', ano);
    if (uf)  params.append('uf', uf);
    const qs = params.toString();
    return qs ? `${basePath}?${qs}` : basePath;
}

// O navegador descreve falhas de rede em inglês; aqui elas viram mensagens para a pessoa.
async function fetchJson(url, { timeoutMs = 20000, ...options } = {}) {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), timeoutMs);
    let response = null;
    let payload = null;
    try {
        response = await fetch(url, { ...options, signal: controller.signal });
        payload = await response.json();
    } catch (error) {
        console.error(`Falha ao carregar ${url}:`, error);
    } finally {
        clearTimeout(timeout);
    }
    if (response?.ok && payload) return payload;
    if (typeof payload?.erro === 'string') throw new Error(payload.erro);
    if (controller.signal.aborted) throw new Error('O servidor demorou para responder. Tente novamente.');
    throw new Error(response
        ? 'O servidor não enviou uma resposta válida. Tente novamente.'
        : 'Não foi possível conectar ao servidor. Verifique a internet e tente novamente.');
}

// ─── LOAD ALL ─────────────────────────────────────────────────────────────────
// Nenhum bloco pode mostrar números de outro filtro: uma resposta atrasada é descartada
// e uma falha limpa o bloco em vez de manter o valor anterior.
async function carregarBloco(path, ids, draw) {
    const sequence = dashboardLoadSequence;
    const elements = ids.map((id) => document.getElementById(id));
    const setState = (state) => elements.forEach(({ parentElement }) => {
        parentElement.dataset.load = state;
        parentElement.setAttribute('aria-busy', String(state === 'loading'));
    });
    setState('loading');
    try {
        const data = await fetchJson(getUrlComFiltros(path));
        if (sequence !== dashboardLoadSequence) return;
        draw(data);
        setState('ready');
    } catch (error) {
        if (sequence !== dashboardLoadSequence) return;
        console.error(`Painel (${path}):`, error);
        elements.forEach(limparBloco);
        setState('error');
        mostrarAvisoPainel(true);
    }
}

function limparBloco(element) {
    if (element.tagName === 'CANVAS') {
        if (typeof Chart !== 'undefined') Chart.getChart(element)?.destroy();
        return;
    }
    cancelAnimationFrame(valueAnimations.get(element.id));
    element.removeAttribute('style');
    element.textContent = '—';
}

function mostrarAvisoPainel(visible) {
    const notice = document.getElementById('dashboard-notice');
    if (!visible && notice.contains(document.activeElement)) {
        document.getElementById('filter-ano').focus();
    }
    notice.hidden = !visible;
}

function carregarTudo() {
    dashboardLoadSequence += 1;
    mostrarAvisoPainel(false);
    carregarResumo();
    carregarTaxaSeveridade();
    carregarEvolucaoAno();
    carregarMortosAno();
    carregarHeatmapHorarios();
    carregarRankingEstados();
    carregarTopCausas();
    carregarDistribuicao();
    carregarRegistros();
    carregarMapa();
}

function agendarAtualizacaoFiltros() {
    clearTimeout(filterReloadTimer);
    filterReloadTimer = setTimeout(carregarTudo, 180);
}

function iniciarComparador() {
    const mode = document.getElementById('compare-mode');
    const stateControls = document.getElementById('compare-state-controls');
    const yearControls = document.getElementById('compare-year-controls');
    if (!mode || !stateControls || !yearControls) return;

    ['compare-uf-a', 'compare-uf-b', 'compare-year-uf'].forEach((id) => {
        const select = document.getElementById(id);
        const selectedValue = select.value;
        const includeAll = id === 'compare-year-uf';
        const options = [];
        if (includeAll) options.push(new Option('Todos os Estados', ''));
        Object.keys(UF_IBGE_CODES).sort().forEach((uf) => options.push(new Option(uf, uf)));
        select.replaceChildren(...options);
        select.value = selectedValue;
    });

    const refreshMode = () => {
        const compareByState = mode.value === 'states';
        stateControls.hidden = !compareByState;
        yearControls.hidden = compareByState;
        agendarAtualizacaoComparacao();
    };
    mode.addEventListener('change', refreshMode);
    ['compare-uf-a', 'compare-uf-b', 'compare-period', 'compare-year-a', 'compare-year-b', 'compare-year-uf']
        .forEach((id) => document.getElementById(id).addEventListener('change', agendarAtualizacaoComparacao));
    carregarComparacao();
}

function agendarAtualizacaoComparacao() {
    clearTimeout(comparisonReloadTimer);
    comparisonReloadTimer = setTimeout(carregarComparacao, 120);
}

async function carregarComparacao() {
    const mode = document.getElementById('compare-mode');
    const status = document.getElementById('comparison-status');
    const tableBody = document.getElementById('comparison-results');
    const labelA = document.getElementById('comparison-label-a');
    const labelB = document.getElementById('comparison-label-b');
    if (!mode || !status || !tableBody || !labelA || !labelB) return;

    const compareByState = mode.value === 'states';
    const sequence = ++comparisonLoadSequence;
    const paramsA = new URLSearchParams();
    const paramsB = new URLSearchParams();
    if (compareByState) {
        const stateA = document.getElementById('compare-uf-a').value;
        const stateB = document.getElementById('compare-uf-b').value;
        const year = document.getElementById('compare-period').value;
        if (stateA === stateB) {
            status.textContent = 'Escolha duas UFs diferentes para comparar.';
            status.dataset.state = 'error';
            tableBody.replaceChildren(makeComparisonMessageRow('Selecione duas UFs diferentes.'));
            return;
        }
        if (year) {
            paramsA.set('ano', year);
            paramsB.set('ano', year);
        }
        paramsA.set('uf', stateA);
        paramsB.set('uf', stateB);
        labelA.textContent = `${stateA} · ${year || 'Todos os anos'}`;
        labelB.textContent = `${stateB} · ${year || 'Todos os anos'}`;
    } else {
        const yearA = document.getElementById('compare-year-a').value;
        const yearB = document.getElementById('compare-year-b').value;
        const state = document.getElementById('compare-year-uf').value;
        if (yearA === yearB) {
            status.textContent = 'Escolha dois anos diferentes para comparar.';
            status.dataset.state = 'error';
            tableBody.replaceChildren(makeComparisonMessageRow('Selecione dois anos diferentes.'));
            return;
        }
        paramsA.set('ano', yearA);
        paramsB.set('ano', yearB);
        if (state) {
            paramsA.set('uf', state);
            paramsB.set('uf', state);
        }
        const scope = state || 'Brasil';
        labelA.textContent = `${yearA} · ${scope}`;
        labelB.textContent = `${yearB} · ${scope}`;
    }

    status.textContent = 'Atualizando os indicadores…';
    status.dataset.state = 'loading';
    tableBody.replaceChildren(makeComparisonMessageRow('Consultando os dados…'));

    try {
        const [dataA, dataB] = await Promise.all([
            fetchJson(`/api/stats_gerais?${paramsA.toString()}`),
            fetchJson(`/api/stats_gerais?${paramsB.toString()}`),
        ]);
        if (sequence !== comparisonLoadSequence) return;

        const metrics = [
            { key: 'total_acidentes', label: 'Acidentes' },
            { key: 'total_mortos', label: 'Mortes' },
            { key: 'total_feridos', label: 'Feridos' },
        ];
        tableBody.replaceChildren(...metrics.map(({ key, label }) => {
            const valueA = dataA[key];
            const valueB = dataB[key];
            const delta = valueB - valueA;
            const row = document.createElement('tr');
            [label, valueA.toLocaleString('pt-BR'), valueB.toLocaleString('pt-BR')]
                .forEach((value) => {
                    const cell = document.createElement('td');
                    cell.textContent = value;
                    row.append(cell);
                });
            const deltaCell = document.createElement('td');
            deltaCell.className = 'comparison-delta';
            const absolute = document.createElement('strong');
            absolute.textContent = `${delta > 0 ? '+' : ''}${delta.toLocaleString('pt-BR')}`;
            const relative = document.createElement('small');
            relative.textContent = valueA > 0
                ? `${delta > 0 ? '+' : ''}${((delta / valueA) * 100).toLocaleString('pt-BR', { maximumFractionDigits: 1 })}% vs A`
                : 'variação percentual indisponível';
            deltaCell.append(absolute, relative);
            row.append(deltaCell);
            return row;
        }));
        status.textContent = 'Comparação atualizada com os resumos preparados do painel.';
        status.dataset.state = 'ready';
    } catch (error) {
        if (sequence !== comparisonLoadSequence) return;
        console.error('Comparação de indicadores:', error);
        status.textContent = error.message;
        status.dataset.state = 'error';
        tableBody.replaceChildren(makeComparisonMessageRow('Não foi possível carregar estes dados.'));
        mostrarAvisoPainel(true);
    }
}

function makeComparisonMessageRow(message) {
    const row = document.createElement('tr');
    const cell = document.createElement('td');
    cell.colSpan = 4;
    cell.textContent = message;
    row.append(cell);
    return row;
}

document.addEventListener('DOMContentLoaded', () => {
    setTimeout(carregarTudo, 120);
    document.getElementById('filter-ano').addEventListener('change', agendarAtualizacaoFiltros);
    document.getElementById('filter-uf').addEventListener('change', agendarAtualizacaoFiltros);
    document.getElementById('distribution-dimension').addEventListener('change', () => carregarDistribuicao());
    document.getElementById('distribution-metric').addEventListener('change', () => carregarDistribuicao());
    ligarPaginacao('distribution', distributionPager, carregarDistribuicao);
    ligarPaginacao('records', recordsPager, carregarRegistros);
    document.getElementById('dashboard-retry').addEventListener('click', () => {
        if (!availableRoads.size) carregarListaRodovias();
        carregarTudo();
        carregarComparacao();
    });
    document.getElementById('filter-br').addEventListener('change', carregarMapa);
    document.getElementById('map-drag-toggle').addEventListener('click', () => {
        mobileMapDraggingEnabled = !mobileMapDraggingEnabled;
        sincronizarArrastoMapa();
    });
    document.querySelectorAll('[data-map-mode]').forEach(button => {
        button.addEventListener('click', () => setAccidentMode(button.dataset.mapMode));
    });
    carregarListaRodovias();
    iniciarComparador();
    carregarSugestoesAnalista();
    carregarStatusAnalista();
});

function sincronizarArrastoMapa() {
    const isTouchMobile = window.matchMedia('(max-width: 900px)').matches
        && (navigator.maxTouchPoints > 0 || window.matchMedia('(pointer: coarse)').matches);
    const toggle = document.getElementById('map-drag-toggle');
    const hint = document.querySelector('.map-touch-hint');

    if (map) {
        if (isTouchMobile && !mobileMapDraggingEnabled) map.dragging.disable();
        else map.dragging.enable();
    }

    if (toggle) {
        toggle.setAttribute('aria-pressed', String(isTouchMobile && mobileMapDraggingEnabled));
        toggle.textContent = mobileMapDraggingEnabled ? 'Desativar arrasto' : 'Mover mapa';
    }
    if (hint && isTouchMobile) {
        hint.textContent = mobileMapDraggingEnabled
            ? 'Arrasto ativo. Desative-o para rolar a página sobre o mapa.'
            : 'Deslize para rolar a página; use “Mover mapa” para deslocar o mapa.';
    }
}

// ─── FORMATTERS ───────────────────────────────────────────────────────────────
const formatNum = (n) => new Intl.NumberFormat('pt-BR').format(n);
const formatDecimal = (n, digits) => n.toLocaleString('pt-BR', {
    minimumFractionDigits: digits,
    maximumFractionDigits: digits,
});
const formatAxis = (n) => n >= 1000 ? `${formatNum(n / 1000)}k` : formatNum(n);

function formatRecordValue(value) {
    return value === null || value === undefined || value === '' ? '—' : String(value);
}

// A origem grava o mês antes do dia (M/D/AA ou MM/DD/AAAA); os mapas novos usam AAAA-MM-DD.
function formatRecordDate(value) {
    const raw = formatRecordValue(value).trim();
    const iso = raw.match(/^(\d{4})-(\d{2})-(\d{2})$/);
    const source = raw.match(/^(\d{1,2})\/(\d{1,2})\/(\d{2}|\d{4})$/);
    let year, month, day;
    if (iso) {
        [year, month, day] = iso.slice(1).map(Number);
    } else if (source) {
        [month, day, year] = source.slice(1).map(Number);
        if (month > 12) [month, day] = [day, month];
        if (year < 100) year += 2000;
    } else {
        return raw;
    }
    const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate();
    if (month < 1 || month > 12 || day < 1 || day > daysInMonth) return raw;

    return `${String(day).padStart(2, '0')}/${String(month).padStart(2, '0')}/${year}`;
}

function appendCell(row, value, className = '') {
    const cell = document.createElement('td');
    cell.textContent = formatRecordValue(value);
    if (className) cell.className = className;
    row.appendChild(cell);
    return cell;
}

// Os botões usam aria-disabled, e não disabled, para não perder o foco do teclado.
function ligarPaginacao(prefix, pager, load) {
    [['previous', -1], ['next', 1]].forEach(([name, step]) => {
        const button = document.getElementById(`${prefix}-${name}`);
        button.addEventListener('click', () => {
            if (button.getAttribute('aria-disabled') !== 'true') load(pager.page + step);
        });
    });
}

function atualizarPaginacao(prefix, { page, total }, loading = false) {
    [['previous', page <= 1], ['next', page >= total]].forEach(([name, blocked]) => {
        document.getElementById(`${prefix}-${name}`)
            .setAttribute('aria-disabled', String(loading || blocked));
    });
    document.getElementById(`${prefix}-page-status`).textContent = total
        ? `Página ${formatNum(page)} de ${formatNum(total)}`
        : '';
}

// Sem `targetPage`, é uma busca nova. Com ela, a página atual fica na tela até a outra
// chegar e continua valendo se a outra falhar.
async function carregarDistribuicao(targetPage) {
    const sequence = ++distributionPager.sequence;
    const isNewSearch = targetPage === undefined;
    const status = document.getElementById('distribution-status');
    const tbody = document.getElementById('distribution-table-body');
    const dimension = document.getElementById('distribution-dimension').value;
    const metric = document.getElementById('distribution-metric').value;
    status.textContent = 'Consultando a distribuição...';
    status.dataset.state = 'loading';
    if (isNewSearch) {
        tbody.replaceChildren();
        Object.assign(distributionPager, { page: 1, total: 0 });
    }
    atualizarPaginacao('distribution', distributionPager, true);

    try {
        const url = new URL(getUrlComFiltros('/api/distribuicao'), window.location.origin);
        url.searchParams.set('dimensao', dimension);
        url.searchParams.set('metrica', metric);
        url.searchParams.set('pagina', String(targetPage ?? 1));
        url.searchParams.set('por_pagina', '25');
        const payload = await fetchJson(url);
        if (!Array.isArray(payload.resultado) || !Number.isInteger(payload.total_paginas)) {
            throw new Error('A API retornou uma distribuição inválida.');
        }
        if (sequence !== distributionPager.sequence) return;

        tbody.replaceChildren(...payload.resultado.map(item => {
            const row = document.createElement('tr');
            appendCell(row, item.valor, 'category-cell');
            ['acidentes', 'mortes', 'feridos', 'feridos_leves', 'feridos_graves',
                'pessoas', 'ilesos', 'ignorados', 'veiculos'].forEach(field => {
                appendCell(row, item[field]);
            });
            return row;
        }));
        tbody.closest('.data-table-scroll').scrollTop = 0;

        Object.assign(distributionPager, { page: payload.pagina, total: payload.total_paginas });
        status.textContent = `${formatNum(payload.total_categorias)} categorias · ${formatNum(payload.total_registros)} registros no recorte.`;
        status.dataset.state = 'ready';
    } catch (error) {
        if (sequence !== distributionPager.sequence) return;
        console.error('Distribuição dos dados:', error);
        status.textContent = isNewSearch
            ? error.message : `A página ${formatNum(targetPage)} não carregou. ${error.message}`;
        status.dataset.state = 'error';
        if (isNewSearch) mostrarAvisoPainel(true);
    }
    atualizarPaginacao('distribution', distributionPager);
}

async function carregarRegistros(targetPage) {
    const sequence = ++recordsPager.sequence;
    const isNewSearch = targetPage === undefined;
    const status = document.getElementById('records-status');
    const tbody = document.getElementById('records-table-body');
    status.textContent = 'Consultando os registros...';
    status.dataset.state = 'loading';
    if (isNewSearch) {
        tbody.replaceChildren();
        Object.assign(recordsPager, { page: 1, total: 0 });
    }
    atualizarPaginacao('records', recordsPager, true);

    try {
        const url = new URL(getUrlComFiltros('/api/registros'), window.location.origin);
        url.searchParams.set('pagina', String(targetPage ?? 1));
        url.searchParams.set('por_pagina', '50');
        const payload = await fetchJson(url);
        if (!Array.isArray(payload.registros) || !Number.isInteger(payload.total_paginas)) {
            throw new Error('A API retornou registros em formato inválido.');
        }
        if (sequence !== recordsPager.sequence) return;

        const visibleFields = [
            'data_inversa', 'horario', 'uf', 'br', 'municipio',
            'condicao_metereologica', 'causa_acidente', 'tipo_acidente',
            'classificacao_acidente', 'mortos', 'feridos'
        ];
        tbody.replaceChildren(...payload.registros.map(record => {
            const row = document.createElement('tr');
            visibleFields.forEach(field => appendCell(
                row,
                field === 'data_inversa' ? formatRecordDate(record[field]) : record[field]
            ));

            const detailsCell = document.createElement('td');
            const details = document.createElement('details');
            const summary = document.createElement('summary');
            summary.textContent = 'Todos os campos';
            const fields = document.createElement('dl');
            fields.className = 'record-fields';
            Object.entries(record).forEach(([field, value]) => {
                const label = document.createElement('dt');
                label.textContent = RECORD_FIELD_LABELS[field] || field;
                const content = document.createElement('dd');
                content.textContent = field === 'data_inversa'
                    ? formatRecordDate(value)
                    : formatRecordValue(value);
                fields.append(label, content);
            });
            details.append(summary, fields);
            detailsCell.appendChild(details);
            row.appendChild(detailsCell);
            return row;
        }));
        tbody.closest('.data-table-scroll').scrollTop = 0;

        Object.assign(recordsPager, { page: payload.pagina, total: payload.total_paginas });
        status.textContent = `${formatNum(payload.registros.length)} registros nesta página · ${formatNum(payload.total_registros)} no recorte.`;
        status.dataset.state = 'ready';
    } catch (error) {
        if (sequence !== recordsPager.sequence) return;
        console.error('Registros completos:', error);
        status.textContent = isNewSearch
            ? error.message : `A página ${formatNum(targetPage)} não carregou. ${error.message}`;
        status.dataset.state = 'error';
        if (isNewSearch) mostrarAvisoPainel(true);
    }
    atualizarPaginacao('records', recordsPager);
}

async function carregarStatusAnalista() {
    const form = document.getElementById('analyst-form');
    const question = document.getElementById('analyst-question');
    const submit = document.getElementById('analyst-submit');
    const status = document.getElementById('analyst-status');
    const charCount = document.getElementById('analyst-char-count');
    if (!form || !question || !submit || !status || !charCount) return;

    question.addEventListener('input', () => {
        charCount.textContent = `${question.value.length}/500`;
    });
    form.addEventListener('submit', enviarPerguntaAnalista);

    try {
        const payload = await fetchJson('/api/analista/status');
        if (typeof payload.habilitado !== 'boolean') {
            throw new Error('Resposta inválida ao verificar a disponibilidade.');
        }
        if (!payload.habilitado) {
            status.textContent = 'Recurso experimental desativado no momento.';
            status.dataset.state = 'disabled';
            return;
        }

        analystEnabled = true;
        question.disabled = false;
        submit.disabled = false;
        definirSugestoesAnalistaHabilitadas(true);
        status.textContent = 'Disponível. As respostas usam somente consultas verificáveis do painel.';
        status.dataset.state = 'ready';
    } catch (error) {
        console.error('Falha ao verificar o analista de dados:', error);
        status.textContent = 'Não foi possível verificar a disponibilidade do analista.';
        status.dataset.state = 'error';
    }
}

function carregarSugestoesAnalista() {
    const container = document.getElementById('analyst-suggestions-list');
    const question = document.getElementById('analyst-question');
    const form = document.getElementById('analyst-form');
    if (!container || !question || !form) return;

    const storageKey = 'prf-analyst-suggestion-group';
    let groupIndex;
    try {
        const previousIndex = Number(sessionStorage.getItem(storageKey) || 0);
        groupIndex = Number.isInteger(previousIndex)
            ? ((previousIndex % ANALYST_SUGGESTION_GROUPS.length) + ANALYST_SUGGESTION_GROUPS.length)
                % ANALYST_SUGGESTION_GROUPS.length
            : 0;
        sessionStorage.setItem(storageKey, String((groupIndex + 1) % ANALYST_SUGGESTION_GROUPS.length));
    } catch {
        groupIndex = Math.floor(Math.random() * ANALYST_SUGGESTION_GROUPS.length);
    }

    container.replaceChildren(...ANALYST_SUGGESTION_GROUPS[groupIndex].map((prompt) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.className = 'analyst-suggestion';
        button.textContent = prompt;
        button.disabled = !analystEnabled;
        button.addEventListener('click', () => {
            if (!analystEnabled || analystBusy) return;
            question.value = prompt;
            question.dispatchEvent(new Event('input', { bubbles: true }));
            form.requestSubmit();
        });
        return button;
    }));
}

function definirSugestoesAnalistaHabilitadas(enabled) {
    document.querySelectorAll('#analyst-suggestions-list .analyst-suggestion')
        .forEach((button) => { button.disabled = !enabled; });
}

// readOnly e aria-disabled mantêm o foco onde a pessoa estava; disabled o jogaria para o início.
function definirAnalistaOcupado(busy) {
    analystBusy = busy;
    document.getElementById('analyst-question').readOnly = busy;
    document.querySelectorAll('#analyst-submit, #analyst-suggestions-list .analyst-suggestion')
        .forEach((button) => button.setAttribute('aria-disabled', String(busy)));
}

async function enviarPerguntaAnalista(event) {
    event.preventDefault();
    const question = document.getElementById('analyst-question');
    const status = document.getElementById('analyst-status');
    const answer = document.getElementById('analyst-answer');
    const resultData = document.getElementById('analyst-result-data');
    const responseContainer = document.getElementById('analyst-response');
    if (!analystEnabled || analystBusy || !question || !status || !answer || !resultData || !responseContainer) return;

    const pergunta = question.value.trim();
    if (!pergunta) return;

    definirAnalistaOcupado(true);
    responseContainer.hidden = true;
    status.textContent = 'Analisando a pergunta e consultando os dados...';
    status.dataset.state = 'loading';

    try {
        const payload = await fetchJson('/api/analista/perguntar', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ pergunta }),
            timeoutMs: 120000,
        });
        if (typeof payload.resposta !== 'string' || typeof payload.fonte !== 'string') {
            throw new Error('A API retornou uma resposta inválida.');
        }

        answer.textContent = payload.resposta;
        const evidence = Array.isArray(payload.consultas)
            ? { consultas: payload.consultas, fonte: payload.fonte }
            : { consulta: payload.consulta, resultado: payload.resultado, fonte: payload.fonte };
        resultData.textContent = JSON.stringify(evidence, null, 2);
        resultData.closest('details').hidden = !(payload.consultas?.length || payload.consulta);
        responseContainer.hidden = false;
        [status.dataset.state, status.textContent] = ANALYST_STATUS_MESSAGES[payload.status]
            ?? ANALYST_STATUS_MESSAGES.respondida;
    } catch (error) {
        console.error('Falha ao consultar o analista de dados:', error);
        status.textContent = error.message;
        status.dataset.state = 'error';
    } finally {
        definirAnalistaOcupado(false);
    }
}

// ─── CHART OPTIONS FACTORY ────────────────────────────────────────────────────
function chartOptions(overrides = {}) {
    return {
        responsive: true,
        maintainAspectRatio: false,
        animation: reducedMotion.matches ? false : { duration: 600, easing: 'easeOutQuart' },
        plugins: {
            legend: { display: false },
            tooltip: {
                backgroundColor: colors.tooltipBg,
                titleColor: colors.accent,
                bodyColor: '#e8eaf2',
                borderColor: 'rgba(0, 200, 255, 0.2)',
                borderWidth: 1,
                padding: 12,
                cornerRadius: 8,
                titleFont: { family: "'Syne', sans-serif", size: 12, weight: '700' },
                bodyFont:  { family: "'Space Mono', monospace", size: 12, weight: '700' },
                callbacks: {
                    label: function(ctx) {
                        const val = ctx.parsed.y ?? ctx.parsed.x ?? ctx.parsed;
                        return `  ${ctx.dataset.label}: ${formatNum(val)}`;
                    }
                }
            }
        },
        scales: {
            x: {
                grid: { color: colors.gridLines, drawBorder: false },
                ticks: { font: { family: "'Space Mono', monospace", size: 10 } }
            },
            y: {
                grid: { color: colors.gridLines, drawBorder: false },
                ticks: {
                    font: { family: "'Space Mono', monospace", size: 10 },
                    precision: 0,
                    callback: formatAxis
                }
            }
        },
        ...overrides
    };
}

function desenharGrafico(id, config) {
    if (typeof Chart === 'undefined') throw new Error('A biblioteca de gráficos não carregou.');
    const canvas = document.getElementById(id);
    Chart.getChart(canvas)?.destroy();
    return new Chart(canvas, config);
}

// ─── KPI ──────────────────────────────────────────────────────────────────────
function carregarTaxaSeveridade() {
    return carregarBloco('/api/taxa_severidade', ['kpi_severidade', 'kpi_comparativo'], (data) => {
        document.getElementById('kpi_severidade').textContent = `${formatDecimal(data.taxa_atual, 2)}%`;

        const comp = document.getElementById('kpi_comparativo');
        if (data.taxa_anterior > 0) {
            const up   = data.variacao >= 0;
            comp.textContent       = `${up ? '▲' : '▼'} ${formatDecimal(Math.abs(data.variacao), 2)} p.p.  ${up ? 'Piora vs ano ant.' : 'Melhora vs ano ant.'}`;
            comp.style.color       = up ? colors.hazard : colors.positive;
            comp.style.borderColor = up ? 'rgba(255,64,64,0.3)' : 'rgba(0,255,135,0.3)';
        } else {
            comp.textContent = 'Sem comparativo disponível';
            comp.removeAttribute('style');
        }
    });
}

function carregarResumo() {
    return carregarBloco('/api/stats_gerais', ['total_acidentes', 'total_mortos', 'total_feridos'], (data) => {
        animateValue('total_acidentes', data.total_acidentes, 1400);
        animateValue('total_mortos',    data.total_mortos,    1400);
        animateValue('total_feridos',   data.total_feridos,   1400);
    });
}

// ─── EVOLUÇÃO ACIDENTES ───────────────────────────────────────────────────────
function carregarEvolucaoAno() {
    return carregarBloco('/api/acidentes_por_ano', ['evolucaoAcidentes'], (data) => {
        const ctx  = document.getElementById('evolucaoAcidentes').getContext('2d');

        const grad = ctx.createLinearGradient(0, 0, 0, 320);
        grad.addColorStop(0, 'rgba(0, 200, 255, 0.35)');
        grad.addColorStop(1, 'rgba(0, 200, 255, 0.00)');

        desenharGrafico('evolucaoAcidentes', {
            type: 'line',
            data: {
                labels: data.labels,
                datasets: [{
                    label: 'Acidentes',
                    data: data.data,
                    borderColor: colors.accent,
                    backgroundColor: grad,
                    borderWidth: 2.5,
                    pointBackgroundColor: '#050810',
                    pointBorderColor: colors.accent,
                    pointBorderWidth: 2,
                    pointRadius: 4,
                    pointHoverRadius: 6,
                    fill: true,
                    tension: 0.4
                }]
            },
            options: chartOptions()
        });
    });
}

// ─── MORTOS POR ANO ───────────────────────────────────────────────────────────
function carregarMortosAno() {
    return carregarBloco('/api/mortos_por_ano', ['evolucaoMortos'], (data) => {
        const ctx  = document.getElementById('evolucaoMortos').getContext('2d');

        const grad = ctx.createLinearGradient(0, 0, 0, 300);
        grad.addColorStop(0, 'rgba(255, 64, 64, 0.8)');
        grad.addColorStop(1, 'rgba(255, 64, 64, 0.15)');

        desenharGrafico('evolucaoMortos', {
            type: 'bar',
            data: {
                labels: data.labels,
                datasets: [{
                    label: 'Mortos',
                    data: data.data,
                    backgroundColor: grad,
                    borderRadius: 5,
                    barPercentage: 0.55

                }]
            },
            options: chartOptions()
        });
    });
}

// ─── HEATMAP HORÁRIOS ─────────────────────────────────────────────────────────
function carregarHeatmapHorarios() {
    return carregarBloco('/api/heatmap_horarios', ['heatmapHorarios'], (data) => {
        desenharGrafico('heatmapHorarios', {
            type: 'bar',
            data: {
                labels: data.labels,
                datasets: [
                    {
                        label: 'Acidentes',
                        data: data.acidentes,
                        backgroundColor: 'rgba(0, 200, 255, 0.45)',
                        borderColor: 'rgba(0, 200, 255, 0.7)',
                        borderWidth: 1,
                        borderRadius: 3,
                        yAxisID: 'y'
                    },
                    {
                        label: 'Severidade (%)',
                        data: data.severidade,
                        type: 'line',
                        borderColor: colors.hazard,
                        backgroundColor: 'transparent',
                        borderWidth: 2.5,
                        pointBackgroundColor: colors.hazard,
                        pointBorderColor: '#050810',
                        pointBorderWidth: 2,
                        pointRadius: 3,
                        yAxisID: 'y1',
                        tension: 0.4,
                        fill: false
                    }
                ]
            },
            options: {
                responsive: true,
                maintainAspectRatio: false,
                animation: reducedMotion.matches ? false : { duration: 600 },
                interaction: { mode: 'index', intersect: false },
                plugins: {
                    legend: {
                        display: true,
                        labels: { font: { family: "'Space Mono', monospace", size: 9 }, color: '#6b7280', boxWidth: 10, padding: 16 }
                    },
                    tooltip: {
                        backgroundColor: colors.tooltipBg,
                        titleColor: colors.accent,
                        bodyColor: '#e8eaf2',
                        borderColor: 'rgba(0,200,255,0.2)',
                        borderWidth: 1,
                        padding: 12,
                        cornerRadius: 8
                    }
                },
                scales: {
                    y:  { type: 'linear', position: 'left',  grid: { color: colors.gridLines }, ticks: { color: colors.accent,  font: { size: 9 }, precision: 0, callback: formatAxis } },
                    y1: { type: 'linear', position: 'right', grid: { drawOnChartArea: false },  ticks: { color: colors.hazard,  font: { size: 9 }, callback: v => `${formatNum(v)}%` } },
                    x:  { grid: { color: colors.gridLines }, ticks: { font: { size: 9 } } }
                }
            }
        });
    });
}

// ─── RANKING ESTADOS ──────────────────────────────────────────────────────────
function carregarRankingEstados() {
    return carregarBloco('/api/ranking_estados', ['rankingEstados'], (data) => {
        // Com uma UF filtrada há uma única barra; a altura do ranking completo a esticaria.
        document.getElementById('rankingEstados').parentElement
            .classList.toggle('single-bar', data.labels.length === 1);
        const bgColors     = data.taxa_severidade.map(t => t > 15 ? 'rgba(255,64,64,0.7)' : t > 12 ? 'rgba(255,107,53,0.65)' : 'rgba(0,200,255,0.55)');
        const borderColors = data.taxa_severidade.map(t => t > 15 ? colors.hazard : t > 12 ? colors.warning : colors.accent);

        desenharGrafico('rankingEstados', {
            type: 'bar',
            data: {
                labels: data.labels,
                datasets: [{
                    label: `Taxa Severidade (%)${data.labels.length > 1 ? ` · ${data.labels.length} maiores` : ''}`,
                    data: data.taxa_severidade,
                    backgroundColor: bgColors,
                    borderColor: borderColors,
                    borderWidth: 1,
                    borderRadius: 5
                    }]
            },
            options: {
                ...chartOptions({ indexAxis: 'y', maintainAspectRatio: false }),
                plugins: {
                    tooltip: {
                        callbacks: {
                            label: function(ctx) {
                                return `  Taxa Severidade: ${formatDecimal(ctx.parsed.x, 2)}%`;
                            }
                        }
                    }
                },
                scales: {
                    x: { beginAtZero: true, suggestedMax: 25, grid: { color: colors.gridLines }, ticks: { font: { family: "'Space Mono', monospace", size: 10 }, callback: v => v + '%' } },
                    y: { grid: { color: colors.gridLines }, ticks: { font: { family: "'Space Mono', monospace", size: 10 } } }
                }
            }
        });
    });
}

// ─── TOP CAUSAS ───────────────────────────────────────────────────────────────
function carregarTopCausas() {
    return carregarBloco('/api/causas', ['causasTabelaBody'], (data) => {
        document.getElementById('causasTabelaBody').replaceChildren(...data.labels.map((causa, i) => {
            const sev = data.taxa_severidade[i];
            const cor = sev > 5 ? colors.hazard : sev > 3 ? colors.warning : colors.accent;
            const row = document.createElement('div');
            row.className = 'causas-tabela-row';
            const cells = [
                [causa],
                [formatNum(data.data[i])],
                [formatNum(data.mortos[i]), colors.hazard],
                [`${formatDecimal(sev, 1)}%`, cor],
            ].map(([text, color = '']) => {
                const cell = document.createElement('span');
                cell.textContent = text;
                cell.style.color = color;
                return cell;
            });
            cells[0].className = 'causa-nome';
            cells[0].title = causa;
            cells[3].style.fontWeight = '700';
            row.append(...cells);
            return row;
        }));
    });
}

// ─── MAPA COM TRAJETOS OFICIAIS E ACIDENTES ──────────────────────────────────
async function carregarListaRodovias() {
    try {
        const [manifestResponse, accidentsResponse] = await Promise.all([
            fetch('/data/roads/manifest.json'),
            fetch('/data/roads/accident_manifest.json')
        ]);
        if (!manifestResponse.ok || !accidentsResponse.ok) throw new Error('Arquivos das rodovias ainda não foram gerados.');
        const [segments, accidents] = await Promise.all([manifestResponse.json(), accidentsResponse.json()]);
        availableRoads = new Set(accidents.map(String));
        const select = document.getElementById('filter-br');
        select.innerHTML = '<option value="">Escolha uma BR</option>' + segments
            .filter(route => availableRoads.has(String(route.br)))
            .map(route => `<option value="${route.br}">BR-${route.br}</option>`).join('');
        document.getElementById('map-status').textContent = `${availableRoads.size} rodovias com acidentes disponíveis. Clique em uma linha ou escolha uma BR.`;
    } catch (error) {
        document.getElementById('map-status').textContent = 'Os dados dos trajetos não estão disponíveis. Gere os dados atualizados para habilitar a seleção por BR.';
        console.error('Rodovias:', error);
    }
}

async function carregarMapa() {
    const sequence = ++mapLoadSequence;
    const filters = {
        ano: document.getElementById('filter-ano').value,
        uf: document.getElementById('filter-uf').value,
        br: document.getElementById('filter-br').value
    };
    const status = document.getElementById('map-status');
    const roadFilterChanged = !renderedMapFilterState
        || renderedMapFilterState.uf !== filters.uf
        || renderedMapFilterState.br !== filters.br;
    status.textContent = 'Atualizando o mapa com os filtros selecionados…';
    if (accidentPointsLayer) accidentPointsLayer.clearLayers();
    if (accidentHeatLayer) accidentHeatLayer.setLatLngs([]);
    if (roadFilterChanged) {
        if (roadLayer && map?.hasLayer(roadLayer)) map.removeLayer(roadLayer);
        if (roadGlowLayer && map?.hasLayer(roadGlowLayer)) map.removeLayer(roadGlowLayer);
        roadLayer = null;
        roadGlowLayer = null;
    }

    try {
        const selectedBr = filters.br;
        let registros;

        if (selectedBr) {
            const [geometry, rows, boundary, states] = await Promise.all([
                carregarJsonEmCache(roadGeometries, 'all', '/data/roads/all.geojson'),
                carregarJsonEmCache(roadAccidents, selectedBr, `/data/roads/accidents/br_${selectedBr}.json`),
                carregarJsonEmCache(roadGeometries, 'brazil', '/data/roads/brazil.geojson'),
                carregarJsonEmCache(roadGeometries, 'states', '/data/roads/states.geojson')
            ]);
            if (sequence !== mapLoadSequence) return;
            if (!Array.isArray(rows)) throw new Error(`Os dados de acidentes da BR-${selectedBr} estão em formato inválido.`);
            registros = rows.filter(row => (!filters.ano || String(row[11]) === filters.ano) && (!filters.uf || row[2] === filters.uf))
                .map(row => ({ latitude: row[0], longitude: row[1], uf: row[2], municipio: row[3], data: row[4], horario: row[5], causa_acidente: row[6], classificacao_acidente: row[7], mortos: row[8], feridos: row[9], km: row[10], ano: row[11] }));
            status.textContent = `BR-${selectedBr}: ${formatNum(registros.length)} acidentes no recorte atual${registros.length > MAX_ROAD_ACCIDENT_POINTS ? ` (amostra de até ${formatNum(MAX_ROAD_ACCIDENT_POINTS)} pontos exibidos)` : ''}. O filtro BR afeta o mapa.`;
            window.selectedRoadGeometry = { geometry, br: selectedBr };
            window.brazilBoundary = boundary;
            window.brazilStates = states;
        } else {
            const [mapRows, geometry, boundary, states] = await Promise.all([
                fetchJson(getUrlComFiltros('/api/mapa', filters)),
                carregarJsonEmCache(roadGeometries, 'all', '/data/roads/all.geojson').catch(() => null),
                carregarJsonEmCache(roadGeometries, 'brazil', '/data/roads/brazil.geojson').catch(() => null),
                carregarJsonEmCache(roadGeometries, 'states', '/data/roads/states.geojson').catch(() => null)
            ]);
            registros = mapRows;
            if (!Array.isArray(registros)) throw new Error('A resposta da API do mapa está em formato inválido.');
            if (sequence !== mapLoadSequence) return;
            status.textContent = filters.uf
                ? `Mapa filtrado para ${filters.uf}${filters.ano ? ` · ${filters.ano}` : ''}. Clique em uma BR ou escolha uma rodovia no seletor.`
                : `Mapa filtrado${filters.ano ? ` para ${filters.ano}` : ''}. Clique em uma BR ou escolha uma rodovia no seletor.`;
            window.selectedRoadGeometry = geometry ? { geometry, br: '' } : null;
            window.brazilBoundary = boundary;
            window.brazilStates = states;
        }

        if (!map) {
            const brazilBounds = L.latLngBounds([-34.0, -74.0], [5.4, -34.7]);
            const brazilPanBounds = L.latLngBounds([-36.0, -76.0], [7.5, -32.0]);
            map = L.map('mapContainer', {
                zoomControl: true,
                attributionControl: true,
                maxBounds: brazilPanBounds,
                maxBoundsViscosity: 0.95,
                minZoom: 3
            });
            sincronizarArrastoMapa();

            [
                ['countryPane', 400], ['statePane', 410], ['roadGlowPane', 420],
                ['roadPane', 430], ['accidentPane', 440]
            ].forEach(([name, zIndex]) => {
                map.createPane(name);
                map.getPane(name).style.zIndex = String(zIndex);
            });
            map.getPane('overlayPane').style.zIndex = '425';

            map.attributionControl.setPrefix('');
            map.attributionControl.addAttribution('Limites: IBGE · Rodovias: DNIT/Infra S.A. · Ocorrências: PRF');

            accidentPointsLayer = L.layerGroup();
            accidentPointsRenderer = L.canvas({ pane: 'accidentPane', padding: 0.5 });
            accidentHeatLayer = L.heatLayer ? L.heatLayer([], {
                radius: 14,
                blur: 8,
                minOpacity: 0.08,
                maxZoom: 8,
                max: 1,
                gradient: { 0.15: '#00c8ff', 0.35: '#54e18b', 0.6: '#ffd84a', 0.82: '#ff832e', 1: '#ff3b4f' }
            }) : null;
            if (!accidentHeatLayer) {
                const heatButton = document.querySelector('[data-map-mode="heat"]');
                if (heatButton) {
                    heatButton.disabled = true;
                    heatButton.title = 'A biblioteca de mapa de calor não carregou.';
                }
            }
            setAccidentMode(accidentMode);
            map.fitBounds(brazilBounds, { padding: [18, 18] });
            map.on('zoomend', atualizarRaioPontos);
            window.addEventListener('resize', () => {
                if (!map) return;
                map.invalidateSize();
                sincronizarArrastoMapa();
            });
        } else {
            accidentPointsLayer.clearLayers();
            if (accidentHeatLayer) accidentHeatLayer.setLatLngs([]);
        }

        if (window.brazilBoundary && window.brazilStates) mostrarMapaBrasil(window.brazilBoundary, window.brazilStates);

        if (window.selectedRoadGeometry) {
            mostrarGeometriaRodovia(window.selectedRoadGeometry.geometry, selectedBr, filters.uf);
        } else if (roadLayer) {
            map.removeLayer(roadLayer);
            roadLayer = null;
            if (roadGlowLayer) map.removeLayer(roadGlowLayer);
            roadGlowLayer = null;
        }

        if (sequence !== mapLoadSequence) return;
        renderedMapFilterState = { uf: filters.uf, br: filters.br };
        if (!selectedBr) ajustarEnquadramentoMapa(filters.uf);
        const fullCount = registros.length;
        if (fullCount > MAX_ROAD_ACCIDENT_POINTS) {
            // Stable sampling keeps the map responsive while retaining broad geographic coverage.
            const stride = Math.ceil(fullCount / MAX_ROAD_ACCIDENT_POINTS);
            registros = registros.filter((_, index) => index % stride === 0).slice(0, MAX_ROAD_ACCIDENT_POINTS);
        }

        const popupStyle = `
            font-family:'Space Mono',monospace;
            background:#060d1a;
            color:#e8eaf2;
            border:1px solid rgba(0,200,255,0.2);
            border-radius:10px;
            padding:0;
            min-width:220px;
        `;

        const heatPoints = [];
        registros.forEach(r => {
            const mortosCor  = r.mortos > 0  ? '#ff4040' : '#6b7280';
            const feridosCor = r.feridos > 0 ? '#FF6B35' : '#6b7280';

            const popup = L.popup({ maxWidth: 280, className: 'custom-popup' }).setContent(`
                <div style="${popupStyle}">
                    <div style="background:rgba(0,200,255,0.08);padding:10px 14px;border-bottom:1px solid rgba(0,200,255,0.1);border-radius:10px 10px 0 0;">
                        <div style="font-size:0.7rem;color:#6b7280;letter-spacing:1px;text-transform:uppercase;">${selectedBr ? `BR-${selectedBr} · KM ${r.km ?? '—'}` : 'Município'}</div>
                        <div style="font-size:0.95rem;font-weight:700;color:#e8eaf2;margin-top:2px;">${r.municipio} / ${r.uf}</div>
                    </div>
                    <div style="padding:10px 14px;display:flex;flex-direction:column;gap:6px;">
                        <div style="font-size:0.68rem;color:#6b7280;">
                            <span style="color:#a0a0b0;">📅</span> ${formatRecordDate(r.data)} às ${r.horario || '—'}
                        </div>
                        <div style="font-size:0.7rem;color:#a0a0b0;line-height:1.4;">
                            <span style="color:#6b7280;">Causa:</span><br>
                            <span style="color:#e8eaf2;">${r.causa_acidente}</span>
                        </div>
                        <div style="font-size:0.68rem;color:#a0a0b0;">
                            <span style="color:#6b7280;">Classificação:</span>
                            <span style="color:#e8eaf2;">${r.classificacao_acidente}</span>
                        </div>
                        <div style="display:flex;gap:12px;margin-top:4px;">
                            <div style="font-size:0.75rem;font-weight:700;color:${mortosCor};">
                                ☠ ${r.mortos} morto${r.mortos !== 1 ? 's' : ''}
                            </div>
                            <div style="font-size:0.75rem;font-weight:700;color:${feridosCor};">
                                🤕 ${r.feridos} ferido${r.feridos !== 1 ? 's' : ''}
                            </div>
                        </div>
                    </div>
                </div>
            `);

            const hasDeaths = Number(r.mortos) > 0;
            heatPoints.push([r.latitude, r.longitude, hasDeaths ? 0.55 : 0.32]);
            const point = L.circleMarker([r.latitude, r.longitude], {
                renderer: accidentPointsRenderer,
                radius: calcularRaioPonto(hasDeaths),
                color: '#f8fafc',
                weight: 1,
                opacity: 0.95,
                fillColor: hasDeaths ? '#ff3b4f' : '#00e5ff',
                fillOpacity: 1
            }).bindPopup(popup);
            point.hasDeaths = hasDeaths;
            accidentPointsLayer.addLayer(point);
        });
        if (accidentHeatLayer) accidentHeatLayer.setLatLngs(heatPoints);
        setAccidentMode(accidentMode);

    } catch(e) {
        if (sequence !== mapLoadSequence) return;
        if (accidentPointsLayer) accidentPointsLayer.clearLayers();
        if (accidentHeatLayer) accidentHeatLayer.setLatLngs([]);
        status.textContent = 'Não foi possível atualizar o mapa. Tente alterar o filtro novamente.';
        console.error('Mapa:', e);
    }
}

function ajustarEnquadramentoMapa(uf) {
    if (!map) return;
    if (uf && stateLayer) {
        const code = UF_IBGE_CODES[uf];
        const bounds = L.latLngBounds();
        stateLayer.eachLayer(layer => {
            const feature = layer.feature || {};
            const stateCode = String(feature.properties?.codarea ?? feature.id ?? '').padStart(2, '0');
            if (stateCode === code) bounds.extend(layer.getBounds());
        });
        if (bounds.isValid()) {
            map.fitBounds(bounds, { padding: [28, 28], maxZoom: 6 });
            return;
        }
    }
    if (countryLayer) map.fitBounds(countryLayer.getBounds(), { padding: [18, 18] });
}

async function carregarJsonEmCache(cache, br, url) {
    if (!cache.has(br)) {
        cache.set(br, fetchJson(url, { timeoutMs: 30000 }));
    }
    const pending = cache.get(br);
    try {
        return await pending;
    } catch (error) {
        if (cache.get(br) === pending) cache.delete(br);
        throw error;
    }
}

function calcularRaioPonto(hasDeaths) {
    const zoom = map?.getZoom() ?? 4;
    const base = Math.max(1.3, Math.min(3.4, 1.3 + (zoom - 4) * 0.42));
    return base + (hasDeaths ? 0.4 : 0);
}

function atualizarRaioPontos() {
    if (!accidentPointsLayer) return;
    accidentPointsLayer.eachLayer(point => point.setRadius(calcularRaioPonto(point.hasDeaths)));
}

function setAccidentMode(mode) {
    if (!['points', 'heat', 'none'].includes(mode)) return;
    if (mode === 'heat' && !accidentHeatLayer) return;
    accidentMode = mode;
    document.querySelectorAll('[data-map-mode]').forEach(button => {
        button.setAttribute('aria-pressed', String(button.dataset.mapMode === mode));
    });
    if (!map || !accidentPointsLayer) return;

    const showPoints = mode === 'points';
    const showHeat = mode === 'heat';
    if (map.hasLayer(accidentPointsLayer) !== showPoints) {
        showPoints ? map.addLayer(accidentPointsLayer) : map.removeLayer(accidentPointsLayer);
    }
    if (accidentHeatLayer && map.hasLayer(accidentHeatLayer) !== showHeat) {
        showHeat ? map.addLayer(accidentHeatLayer) : map.removeLayer(accidentHeatLayer);
    }
}

function mostrarMapaBrasil(country, states) {
    if (countryLayer || !map) return;
    countryLayer = L.geoJSON(country, {
        pane: 'countryPane',
        style: { color: '#00d7f5', weight: 2, opacity: 0.9, fillColor: '#0a1728', fillOpacity: 1 },
        interactive: false
    }).addTo(map);
    const stateColors = ['#0b1c30', '#0d2036', '#0a1a2e', '#0c2239'];
    const stateNames = {
        '11': 'Rondônia', '12': 'Acre', '13': 'Amazonas', '14': 'Roraima', '15': 'Pará', '16': 'Amapá', '17': 'Tocantins',
        '21': 'Maranhão', '22': 'Piauí', '23': 'Ceará', '24': 'Rio Grande do Norte', '25': 'Paraíba', '26': 'Pernambuco',
        '27': 'Alagoas', '28': 'Sergipe', '29': 'Bahia', '31': 'Minas Gerais', '32': 'Espírito Santo', '33': 'Rio de Janeiro',
        '35': 'São Paulo', '41': 'Paraná', '42': 'Santa Catarina', '43': 'Rio Grande do Sul', '50': 'Mato Grosso do Sul',
        '51': 'Mato Grosso', '52': 'Goiás', '53': 'Distrito Federal'
    };
    stateLayer = L.geoJSON(states, {
        pane: 'statePane',
        style: feature => {
            const id = Number(feature.id ?? feature.properties?.id ?? feature.properties?.codarea ?? 0);
            return {
                color: '#1b4664',
                weight: 1,
                opacity: 0.9,
                fillColor: stateColors[Math.abs(id) % stateColors.length],
                fillOpacity: 0.88
            };
        },
        onEachFeature: (feature, layer) => {
            const properties = feature.properties || {};
            const code = String(properties.codarea || feature.id || '');
            const name = properties.nome || properties.NM_UF || properties.name || stateNames[code] || 'Estado';
            layer.bindTooltip(name, { sticky: true, className: 'map-state-tooltip' });
        }
    }).addTo(map);
}

function mostrarGeometriaRodovia(collection, br, uf) {
    if (roadLayer) map.removeLayer(roadLayer);
    if (roadGlowLayer) map.removeLayer(roadGlowLayer);
    const visibleRoute = feature => (!uf || feature.properties.uf === uf) && (!br || feature.properties.br === br);

    if (br) {
        roadGlowLayer = L.geoJSON(collection, {
            pane: 'roadGlowPane',
            renderer: L.canvas({ pane: 'roadGlowPane', padding: 0.5 }),
            filter: visibleRoute,
            interactive: false,
            style: { color: '#00b8ff', weight: 8, opacity: 0.14 }
        }).addTo(map);
    } else {
        roadGlowLayer = null;
    }

    roadLayer = L.geoJSON(collection, {
        pane: 'roadPane',
        renderer: L.canvas({ pane: 'roadPane', padding: 0.5 }),
        filter: visibleRoute,
        style: br
            ? { color: '#00e5ff', weight: 3.5, opacity: 0.92 }
            : { color: '#00a9c7', weight: 1.8, opacity: 0.58 },
        onEachFeature: (feature, layer) => {
            const featureBr = String(feature.properties.br);
            layer.bindTooltip(`BR-${featureBr}${feature.properties.uf ? ` · ${feature.properties.uf}` : ''}`);
            layer.on('click', () => {
                const select = document.getElementById('filter-br');
                if (!availableRoads.has(featureBr)) {
                    document.getElementById('map-status').textContent = `BR-${featureBr}: sem acidentes registrados nesta base.`;
                    return;
                }
                select.value = featureBr;
                carregarMapa();
            });
        }
    }).addTo(map);
    if (br) {
        const selectedSegments = L.geoJSON(collection, { filter: feature => feature.properties.br === br && (!uf || feature.properties.uf === uf) });
        const bounds = selectedSegments.getBounds();
        if (bounds.isValid()) map.fitBounds(bounds, { padding: [32, 32], maxZoom: 8 });
    }
}

// ─── ANIMATE VALUE ────────────────────────────────────────────────────────────
function animateValue(id, end, duration) {
    const element = document.getElementById(id);
    cancelAnimationFrame(valueAnimations.get(id));
    if (reducedMotion.matches) {
        element.textContent = formatNum(end);
        return;
    }
    let startedAt;
    const step = (now) => {
        startedAt ??= now;
        const progress = Math.min(1, (now - startedAt) / duration);
        element.textContent = formatNum(Math.round(end * progress));
        if (progress < 1) valueAnimations.set(id, requestAnimationFrame(step));
    };
    valueAnimations.set(id, requestAnimationFrame(step));
}

