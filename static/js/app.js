/* 城市空气质量多维分析与可视化系统 —— 前端控制器
 *
 * 结构：
 *   1. 工具函数            2. 图表实例管理        3. 视图渲染
 *   4. 地图注册            5. 导航与初始化
 *
 * 所有图表基于本地 ECharts 5.5.1，地图 GeoJSON 亦为本地文件，断网可完整运行。
 */
(function () {
  'use strict';

  /* ====================== 1. 工具函数 ====================== */

  var GRADE_NAMES = ['优', '良', '轻度污染', '中度污染', '重度污染', '严重污染'];
  var GRADE_COLORS = ['#00c853', '#c8d400', '#ff8000', '#ef2b2b', '#99004c', '#6e001f'];
  var PALETTE = ['#1f5fbf', '#d92b2b', '#0f8f86', '#d98218', '#6c4bd4',
                 '#1f8a4c', '#c2185b', '#00838f', '#8d6e63', '#455a64'];

  function $(sel, root) { return (root || document).querySelector(sel); }
  function $$(sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }

  function num(v, digits) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toFixed(digits === undefined ? 1 : digits);
  }

  function intFmt(v) {
    if (v === null || v === undefined || isNaN(v)) return '—';
    return Number(v).toLocaleString('en-US');
  }

  function toast(msg) {
    var t = $('#toast');
    if (!t) { t = document.createElement('div'); t.id = 'toast'; t.className = 'toast'; document.body.appendChild(t); }
    t.textContent = msg;
    t.classList.add('show');
    clearTimeout(t._timer);
    t._timer = setTimeout(function () { t.classList.remove('show'); }, 4200);
  }

  // 调试模式：?debug=1 时把脚本错误直接显示在页面上，便于截图排查
  var DEBUG = /(?:^|[?&])debug=1/.test(location.search);
  var _rawConsoleError = console.error.bind(console);   // 保留原始 console，避免递归

  function appendErr(text) {
    if (!DEBUG) return;
    var box = document.getElementById('errbox');
    if (!box) {
      box = document.createElement('div');
      box.id = 'errbox';
      box.style.cssText = 'position:fixed;left:0;right:0;bottom:0;z-index:9999;' +
        'background:#7a1010;color:#fff;font:12px/1.5 Consolas,monospace;' +
        'padding:8px 12px;max-height:38vh;overflow:auto;white-space:pre-wrap';
      document.body.appendChild(box);
    }
    box.textContent += text + '\n';
  }

  function reportError(msg) {
    _rawConsoleError(msg);
    appendErr(String(msg));
  }
  if (DEBUG) {
    window.addEventListener('error', function (e) {
      reportError('[error] ' + e.message + ' @ ' + (e.filename || '') + ':' + (e.lineno || ''));
    });
    window.addEventListener('unhandledrejection', function (e) {
      reportError('[reject] ' + (e.reason && (e.reason.stack || e.reason.message || e.reason)));
    });
    // ECharts 的告警（如地图未注册）只走 console，不会触发 error 事件，需要一并接管
    ['error', 'warn'].forEach(function (k) {
      var orig = console[k].bind(console);
      console[k] = function () {
        try {
          appendErr('[' + k + '] ' + Array.prototype.join.call(arguments, ' '));
        } catch (e) { /* 忽略 */ }
        orig.apply(null, arguments);
      };
    });
  }

  function getJSON(url) {
    return fetch(url, { headers: { 'Accept': 'application/json' } })
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status + ' ' + url);
        return r.json();
      })
      .then(function (d) {
        if (d && d.ok === false) throw new Error(d.error || '接口返回错误');
        return d;
      })
      .catch(function (e) { toast('数据加载失败：' + e.message); throw e; });
  }

  function fillSelect(sel, items, value, label) {
    sel.innerHTML = '';
    items.forEach(function (it) {
      var o = document.createElement('option');
      o.value = it[value];
      o.textContent = it[label];
      sel.appendChild(o);
    });
  }

  function gradeTag(level) {
    var i = GRADE_NAMES.indexOf(level);
    var c = i >= 0 ? GRADE_COLORS[i] : '#999';
    return '<span class="tag" style="background:' + c + '">' + level + '</span>';
  }

  /* ---------------- 日期区间工具（新增） ---------------- */
  function isoToDate(iso) { return new Date(iso + 'T00:00:00'); }
  function dateToIso(d) {
    function p(n) { return (n < 10 ? '0' : '') + n; }
    return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate());
  }
  function last12Start(endIso) {
    var d = isoToDate(endIso);
    d.setFullYear(d.getFullYear() - 1);
    d.setDate(d.getDate() + 1);
    return dateToIso(d);
  }
  function presetRange(preset) {
    var ge = State.dataEnd, gs = State.dataStart, y;
    if (preset === 'last12') return { start: last12Start(ge), end: ge };
    if (preset === 'thisyear') return { start: ge.slice(0, 4) + '-01-01', end: ge };
    if (preset === 'lastyear') {
      y = String(Number(ge.slice(0, 4)) - 1);
      return { start: y + '-01-01', end: y + '-12-31' };
    }
    return { start: gs, end: ge };
  }
  function readRange(startId, endId) {
    var s = $(startId).value, e = $(endId).value;
    if (!s || !e) { toast('请先选择起始日期和结束日期'); return null; }
    if (s > e) { toast('起始日期不能晚于结束日期'); return null; }
    if (s < State.dataStart || e > State.dataEnd) {
      toast('所选时段超出数据范围：' + State.dataStart + ' ~ ' + State.dataEnd);
      return null;
    }
    return { start: s, end: e };
  }

  /* ====================== 2. 图表实例管理 ====================== */

  // 静态渲染模式：?noanim=1 关闭动画，便于用无头浏览器批量导出图文
  // （说明书中需要插入系统界面截图时使用，避免动画未结束导致画面残缺）
  var NO_ANIM = /(?:^|[?&])noanim=1/.test(location.search);

  var charts = {};

  function chart(id) {
    var node = document.getElementById(id);
    if (!node) return null;
    var inst = charts[id];
    if (!inst || inst.isDisposed()) {
      // 容器未渲染（隐藏视图宽度为 0）时先给一个尺寸，避免 ECharts 警告
      inst = echarts.init(node, null, {
        renderer: 'canvas',
        width: node.clientWidth || 640,
        height: node.clientHeight || 320
      });
      charts[id] = inst;
    }
    return inst;
  }

  function render(id, option, keep) {
    var inst = chart(id);
    if (!inst) return;
    if (NO_ANIM) option.animation = false;
    if (!keep) inst.clear();
    inst.setOption(option, true);
  }

  function resizeAll() {
    Object.keys(charts).forEach(function (k) {
      var c = charts[k];
      if (c && !c.isDisposed() && c.getDom().clientWidth > 0) c.resize();
    });
  }

  var resizeTimer = null;
  window.addEventListener('resize', function () {
    clearTimeout(resizeTimer);
    resizeTimer = setTimeout(resizeAll, 140);
  });

  /* ====================== 3. 全局状态 ====================== */

  var State = {
    meta: null,
    cities: [],
    years: [],
    view: 'overview',
    cmpTrend: null,
    dataStart: '',
    dataEnd: '',
    updPoll: null,
    updShown: false,
    loaded: {}
  };

  var VIEW_META = {
    overview: ['数据总览', '数据覆盖范围、清洗质量与等级结构'],
    pattern: ['时空格局', '全国与河南省两个尺度的空间分布和年度、季节演变'],
    compare: ['多区域对比', '多城市污染物结构、浓度水平与改善速度的对比'],
    episodes: ['污染过程', '连续污染事件的识别、统计与区域同步性'],
    forecast: ['智能预测', '未来 7 天 AQI 预测与多模型对比评价'],
    report: ['报告导出', '导出可直接用于说明书的统计表']
  };

  /* ====================== 4. 地图注册 ====================== */

  var geoReady = { china: false, henan: false };

  function loadGeo(name, path) {
    if (geoReady[name]) return Promise.resolve();
    reportError('[geo] 开始加载 ' + name);
    return fetch(path).then(function (r) { return r.json(); }).then(function (geo) {
      // 过滤掉无名要素，避免 ECharts 区域匹配告警
      geo.features = (geo.features || []).filter(function (f) {
        return f.properties && f.properties.name;
      });
      echarts.registerMap(name, geo);
      geoReady[name] = true;
      reportError('[geo] 注册完成 ' + name + ' features=' + geo.features.length);
    }).catch(function (e) {
      reportError('[geo] 加载失败 ' + name + ' :: ' + (e && e.message));
      toast('地图数据加载失败：' + name);
      throw e;
    });
  }

  function gradeOf(aqi) {
    if (aqi === null || aqi === undefined || isNaN(aqi)) return null;
    var bounds = [50, 100, 150, 200, 300];
    for (var i = 0; i < bounds.length; i++) {
      if (aqi <= bounds[i]) return GRADE_NAMES[i];
    }
    return GRADE_NAMES[5];
  }

  function continuousVisualMap(values, colors) {
    var vals = values.filter(function (v) { return v !== null && v !== undefined && !isNaN(v); });
    var min = vals.length ? Math.min.apply(null, vals) : 0;
    var max = vals.length ? Math.max.apply(null, vals) : 100;
    if (max - min < 1) { max = min + 1; }
    return {
      type: 'continuous', min: Math.floor(min), max: Math.ceil(max),
      inRange: { color: colors || ['#3fae6a', '#cfd437', '#e8703a', '#b02b3f'] },
      orient: 'horizontal', left: 'center', bottom: 0, itemWidth: 12, itemHeight: 90,
      textStyle: { fontSize: 10, color: '#5b6b86' },
      formatter: function (v) { return num(v, 0); }
    };
  }

  /* 地图统一用「按实际范围自适应」的连续色阶：
     若用 AQI 六级固定配色，遇到全市都落在「良」的年份（如 2025 年河南各市）
     整张图会是一片同色，看不出城市间差异，与「分层对比」的目的相反。 */
  function mapVisualMap(values, metric) {
    var vm = continuousVisualMap(values);
    vm.text = [METRIC_LABEL[metric] + (METRIC_UNIT[metric] || ''), ''];
    return vm;
  }

  /* ====================== 5. 视图：数据总览 ====================== */

  function renderOverview() {
    getJSON('/api/overview').then(function (d) {
      var t = d.totals;

      // KPI
      var kpis = [
        { label: '覆盖城市', value: intFmt(t.cities), sub: '地级及以上城市（当前已抓取）', color: '#1f5fbf' },
        { label: '有效日度记录', value: intFmt(t.rows), sub: '清洗后明细条数', color: '#0f8f86' },
        { label: '时间跨度', value: (t.global_start || '').slice(0, 7) + ' ~ ' + (t.global_end || '').slice(0, 7), sub: '日度监测数据', color: '#6c4bd4' },
        { label: '识别污染过程', value: intFmt(t.episodes), sub: '连续 ≥3 天 AQI > 100', color: '#d98218' }
      ];
      $('#kpis').innerHTML = kpis.map(function (k) {
        return '<div class="kpi" style="border-left-color:' + k.color + '">' +
          '<div class="k-label">' + k.label + '</div>' +
          '<div class="k-value">' + k.value + '</div>' +
          '<div class="k-sub">' + k.sub + '</div></div>';
      }).join('');

      // 等级构成（环形图）
      render('chartLevel', {
        tooltip: {
          trigger: 'item',
          formatter: function (p) { return p.name + '<br/>' + intFmt(p.value) + ' 天 （' + p.percent + '%）'; }
        },
        legend: { orient: 'vertical', right: 6, top: 'middle', itemWidth: 10, itemHeight: 10, textStyle: { fontSize: 11 } },
        series: [{
          type: 'pie', radius: ['46%', '68%'], center: ['38%', '50%'],
          avoidLabelOverlap: true,
          itemStyle: { borderColor: '#fff', borderWidth: 2 },
          label: { show: false },
          data: d.levels.map(function (l) {
            return { name: l.level, value: l.n, itemStyle: { color: l.color } };
          })
        }]
      });

      // 覆盖时间轴：比「缺测率横条图」更能说明数据治理情况——
      // 一眼即可看出哪些城市从 2015 年才开始有记录、哪些年份是空白
      var cs = d.cities.slice().sort(function (a, b) {
        return String(a.first_date).localeCompare(String(b.first_date)) ||
               a.name.localeCompare(b.name, 'zh');
      });
      // 城市很多时（337 城）不能每城一行铺开：固定高度 + 纵向 dataZoom 滚动查看
      var huge = cs.length > 60;
      var node = document.getElementById('chartCoverage');
      if (node) {
        var want = huge ? 560 : Math.max(300, cs.length * 22 + 60);
        if (node.style.height !== want + 'px') {
          node.style.height = want + 'px';
          if (charts.chartCoverage) charts.chartCoverage.resize();
        }
      }
      var covRows = cs.map(function (c, i) {
        return {
          value: [new Date(c.first_date).getTime(), new Date(c.last_date).getTime(),
                  i, c.missing_rate, c.name, c.n_rows],
          itemStyle: { color: c.missing_rate > 1.5 ? '#d98218' : (c.partial ? '#6c4bd4' : '#1f8a4c') }
        };
      });
      function covItem(params, api) {
        var s = api.coord([api.value(0), api.value(2)]);
        var e = api.coord([api.value(1), api.value(2)]);
        var h = Math.max(6, api.size([0, 1])[1] * 0.56);
        return {
          type: 'rect',
          shape: { x: s[0], y: s[1] - h / 2, width: Math.max(e[0] - s[0], 2), height: h, r: 2 },
          style: api.style({ opacity: .88 })
        };
      }
      render('chartCoverage', {
        tooltip: {
          formatter: function (p) {
            if (!p.data || !p.data.value) return '';
            var v = p.data.value;
            return '<b>' + v[4] + '</b><br/>' +
              new Date(v[0]).toISOString().slice(0, 10) + ' ~ ' +
              new Date(v[1]).toISOString().slice(0, 10) + '<br/>' +
              '记录 ' + intFmt(v[5]) + ' 条　缺测率 ' + num(v[3], 2) + '%';
          }
        },
        grid: { left: 66, right: huge ? 48 : 18, top: 16, bottom: 34 },
        xAxis: { type: 'time', axisLabel: { fontSize: 10 }, splitLine: { show: false } },
        yAxis: {
          type: 'category', data: cs.map(function (c) { return c.name; }),
          axisLabel: { fontSize: 10 }, axisTick: { show: false },
          splitLine: { lineStyle: { color: '#f4f7fc' } }
        },
        dataZoom: huge
          ? [{ type: 'inside', xAxisIndex: 0 },
             { type: 'slider', yAxisIndex: 0, right: 8, width: 14, top: 16, bottom: 34,
               start: 0, end: Math.round(30 / cs.length * 100), textStyle: { fontSize: 9 } },
             { type: 'inside', yAxisIndex: 0 }]
          : [{ type: 'inside', xAxisIndex: 0 }],
        series: [{ type: 'custom', renderItem: covItem, encode: { x: [0, 1], y: 2 }, data: covRows }]
      });

      // 台账表
      var tb = $('#tableQuality tbody');
      tb.innerHTML = d.cities.map(function (c) {
        var nameCell = '<b>' + c.name + '</b>' + (c.partial
          ? ' <span class="tag" style="background:#d98218">部分覆盖</span>' : '');
        return '<tr>' +
          '<td>' + nameCell + '</td>' +
          '<td>' + (c.province_short || '—') + '</td>' +
          '<td>' + (c.cluster || '—') + '</td>' +
          '<td class="num">' + intFmt(c.n_rows) + '</td>' +
          '<td class="num">' + intFmt(c.expected_days) + '</td>' +
          '<td class="num">' + intFmt(c.missing_days) + '</td>' +
          '<td class="num">' + num(c.missing_rate, 2) + '%</td>' +
          '<td class="num">' + num(c.gap_rate, 2) + '%</td>' +
          '<td class="num">' + num(c.good_rate, 1) + '%</td>' +
          '<td class="num">' + num(c.aqi_mean, 1) + '</td>' +
          '<td class="num">' + num(c.pm25_mean, 1) + '</td>' +
          '<td class="num">' + intFmt(c.heavy_days) + '</td>' +
          '<td>' + (c.first_date || '') + ' ~ ' + (c.last_date || '') + '</td>' +
          '</tr>';
      }).join('');
      // 覆盖时间轴的高度由城市数决定，布局变化后需要让同行的饼图跟着重算尺寸
      setTimeout(resizeAll, 60);
    });
  }

  /* ====================== 6. 视图：时空格局 ====================== */

  function renderPattern() {
    var rg = readRange('#patStart', '#patEnd');
    if (!rg) return;
    var rangeQ = '&start=' + encodeURIComponent(rg.start) + '&end=' + encodeURIComponent(rg.end);
    var metric = $('#patMetric').value;
    $('#patHint').textContent = rg.start + ' ~ ' + rg.end + ' · ' +
      $('#patMetric').selectedOptions[0].textContent + '（按日明细聚合）';

    Promise.all([loadGeo('china', '/static/geo/china.json'),
                 loadGeo('henan', '/static/geo/henan.json'),
                 getJSON('/api/pattern/map?metric=' + metric + rangeQ)])
      .then(function (res) {
        var d = res[2];
        reportError('[map] 数据就绪 points=' + (d.points || []).length);
        try {
          drawChinaMap(d, metric);
          reportError('[map] 全国图已绘制');
        } catch (e) { reportError('全国地图：' + (e && e.stack || e)); }
        try {
          drawHenanMap(d, metric);
        } catch (e) { reportError('河南地图：' + (e && e.stack || e)); }
      })
      .catch(function (e) { reportError('地图数据：' + (e && e.stack || e)); });

    var group = ($('#patGroup') && $('#patGroup').value) || 'cluster';
    getJSON('/api/pattern/trend?metric=' + metric + '&group=' + group + rangeQ).then(function (d) {
      try { drawTrend(d, metric); } catch (e) { reportError('趋势：' + (e && e.stack || e)); }
    });

    getJSON('/api/pattern/rank?metric=' + metric + rangeQ)
      .then(function (d) {
        try { drawRank(d, metric); } catch (e) { reportError('排名：' + (e && e.stack || e)); }
      });

    var city = $('#patCity').value || (State.cities[0] && State.cities[0].slug);
    if (city) {
      getJSON('/api/pattern/season?city=' + city + rangeQ).then(function (d) {
        try { drawSeason(d); } catch (e) { reportError('热力图：' + (e && e.stack || e)); }
        try { drawProfile(d); } catch (e) { reportError('廓线：' + (e && e.stack || e)); }
      });
    }
  }

  var METRIC_LABEL = { aqi: 'AQI', pm25: 'PM2.5', o3: 'O3', good: '优良率', heavy: '重污染天数' };
  var METRIC_UNIT = { aqi: '', pm25: ' μg/m³', o3: ' μg/m³', good: '%', heavy: ' 天' };

  function drawChinaMap(d, metric) {
    var pts = d.points.filter(function (p) { return p.lon && p.lat; });
    var values = pts.map(function (p) { return p.value; });

    render('chartChina', {
      tooltip: {
        formatter: function (p) {
          if (!p.data) return p.name;
          var o = p.data.raw;
          var g = metric === 'aqi' ? gradeOf(o.value) : null;
          return '<b>' + o.name + '</b>（' + o.province_short + ' · ' + o.cluster + '）<br/>' +
            METRIC_LABEL[metric] + '：' + num(o.value, 1) + METRIC_UNIT[metric] +
            (g ? '（' + g + '）' : '') + '<br/>' +
            '优良率 ' + num(o.good_rate, 1) + '%　重污染 ' + intFmt(o.heavy_days) + ' 天';
        }
      },
      geo: {
        map: 'china', roam: true, zoom: 1.15, center: [108, 36],
        itemStyle: { areaColor: '#f1f5fb', borderColor: '#cfd9e8', borderWidth: .6 },
        emphasis: { itemStyle: { areaColor: '#e3ecfa' }, label: { show: false } },
        label: { show: false }
      },
      visualMap: mapVisualMap(values, metric),
      series: [{
        type: 'scatter', coordinateSystem: 'geo',
        data: pts.map(function (p) {
          return { name: p.name, value: [p.lon, p.lat, p.value], raw: p };
        }),
        symbolSize: function (val) {
          // AQI 越高点越大，便于识别重点区域
          return metric === 'aqi' ? 6 + Math.min(10, val[2] / 25) : 9;
        },
        itemStyle: { borderColor: '#fff', borderWidth: 1.2, opacity: .92 },
        label: {
          show: pts.length <= 60, position: 'right', fontSize: 9.5, color: '#3d4c66',
          formatter: function (p) { return p.name; }
        },
        labelLayout: { hideOverlap: true },
        emphasis: { label: { show: true, fontWeight: 'bold' }, itemStyle: { borderWidth: 2 } }
      }]
    });
  }

  function drawHenanMap(d, metric) {
    var data = d.henan;
    var values = data.map(function (x) { return x.value; });

    render('chartHenan', {
      tooltip: {
        formatter: function (p) {
          if (p.value === undefined || p.value === null || isNaN(p.value)) return p.name + '<br/>暂无数据';
          return '<b>' + p.name + '</b><br/>' + METRIC_LABEL[metric] + '：' +
            num(p.value, 1) + METRIC_UNIT[metric];
        }
      },
      geo: {
        map: 'henan', roam: true, zoom: 1.05,
        itemStyle: { areaColor: '#f1f5fb', borderColor: '#cfd9e8' },
        label: { show: true, fontSize: 9, color: '#5b6b86' },
        emphasis: { itemStyle: { areaColor: '#e3ecfa' }, label: { color: '#16213a' } }
      },
      visualMap: mapVisualMap(values, metric),
      series: [{
        type: 'map', map: 'henan', geoIndex: 0,
        data: data
      }]
    });
  }

  /* 逐城市趋势时 337 个城市不能都画成彩线：改为「重点城市着色 + 其余城市灰色背景」，
     并在提示框中给出背景城市的中位数，既保留整体分布又能看清重点城市的轨迹。 */
  var TREND_FOCUS = ['zhengzhou', 'kaifeng', 'xinxiang', 'beijing', 'shanghai',
                     'guangzhou', 'chengdu', 'shenzhen'];

  function median(arr) {
    var v = arr.filter(function (x) { return x !== null && x !== undefined && !isNaN(x); });
    if (!v.length) return null;
    v.sort(function (a, b) { return a - b; });
    var m = v.length >> 1;
    return v.length % 2 ? v[m] : (v[m - 1] + v[m]) / 2;
  }

  function drawTrend(d, metric) {
    var clusterMode = d.group === 'cluster';
    var bold = (d.group === 'cluster' || d.group === 'national');
    var all = d.series.slice().sort(function (a, b) {
      var la = a.data.filter(function (v) { return v !== null && v !== undefined; });
      var lb = b.data.filter(function (v) { return v !== null && v !== undefined; });
      return (lb[lb.length - 1] || 0) - (la[la.length - 1] || 0);
    });

    // 城市过多时的「重点 + 背景」模式
    var many = (d.group === 'city' && all.length > 20);
    var focus = [], bg = [];
    if (many) {
      all.forEach(function (s) {
        if (TREND_FOCUS.indexOf(s.slug) >= 0) focus.push(s); else bg.push(s);
      });
      // 按 TREND_FOCUS 顺序排列，颜色固定对应城市
      focus.sort(function (a, b) {
        return TREND_FOCUS.indexOf(a.slug) - TREND_FOCUS.indexOf(b.slug);
      });
    }

    var series;
    if (many) {
      series = bg.map(function (s, i) {
        return {
          name: '__bg__' + i, type: 'line', data: s.data,
          smooth: .22, symbol: 'none', silent: true, animation: false,
          lineStyle: { width: 1, color: '#b7c5d9', opacity: .38 },
          emphasis: { disabled: true },
          tooltip: { show: false }
        };
      }).concat(focus.map(function (s, i) {
        var col = PALETTE[i % PALETTE.length];
        return {
          name: s.name, type: 'line', data: s.data,
          smooth: .22, symbol: 'circle', symbolSize: 5, connectNulls: true,
          itemStyle: { color: col }, lineStyle: { width: 2.4, color: col },
          emphasis: { focus: 'series' }
        };
      }));
    } else {
      series = all.map(function (s) {
        return {
          name: s.name, type: 'line', data: s.data,
          smooth: .22, symbol: 'circle', symbolSize: 5, connectNulls: true,
          lineStyle: { width: bold ? 2.8 : 1.8 },
          emphasis: { focus: 'series' }
        };
      });
    }

    render('chartTrend', {
      color: PALETTE,
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          if (!many) {
            var out = [ps[0].axisValue];
            ps.forEach(function (p) {
              out.push(p.marker + p.seriesName + '：' + num(p.value, 1) + (METRIC_UNIT[metric] || ''));
            });
            return out.join('<br/>');
          }
          // 背景模式：只列重点城市，另给背景中位数
          var yi = ps[0].dataIndex;
          var lines = ['<b>' + d.years[yi] + ' 年</b>'];
          focus.forEach(function (s) {
            var v = s.data[yi];
            if (v === null || v === undefined) return;
            lines.push('<span style="color:' + PALETTE[focus.indexOf(s) % PALETTE.length] + '">●</span> ' +
                       s.name + '：' + num(v, 1) + (METRIC_UNIT[metric] || ''));
          });
          var med = median(bg.map(function (s) { return s.data[yi]; }));
          if (med !== null) {
            lines.push('<span style="color:#9aa9bd">—</span> 其余 ' + bg.length + ' 市中位数：' +
                       num(med, 1) + (METRIC_UNIT[metric] || ''));
          }
          return lines.join('<br/>');
        }
      },
      legend: {
        top: 0, type: 'scroll', itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 },
        data: many ? focus.map(function (s) { return s.name; }) : undefined
      },
      grid: { left: 48, right: 26, top: 44, bottom: 26 },
      xAxis: {
        type: 'category', data: d.years, boundaryGap: false,
        axisLine: { lineStyle: { color: '#e4eaf3' } }, axisLabel: { fontSize: 11 }
      },
      yAxis: {
        type: 'value', name: METRIC_LABEL[metric] + METRIC_UNIT[metric],
        nameTextStyle: { fontSize: 11, color: '#6b7a93', padding: [0, 0, 6, 0] },
        axisLabel: { fontSize: 11 }, splitLine: { lineStyle: { color: '#eef2f8' } }
      },
      series: series
    });
  }

  function drawRank(d, metric) {
    var items = d.items.slice(0, 15).reverse();
    render('chartRank', {
      grid: { left: 72, right: 56, top: 12, bottom: 22 },
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: function (ps) {
          var o = ps[0];
          return o.name + '<br/>' + METRIC_LABEL[metric] + '：' + num(o.value, 1) + METRIC_UNIT[metric];
        }
      },
      xAxis: { type: 'value', min: 0, axisLabel: { fontSize: 10 }, splitLine: { lineStyle: { color: '#eef2f8' } } },
      yAxis: { type: 'category', data: items.map(function (x) { return x.name; }), axisLabel: { fontSize: 11 }, axisTick: { show: false } },
      series: [{
        type: 'bar', barWidth: 13,
        data: items.map(function (x) {
          return { value: x.value, itemStyle: { color: '#1f5fbf', borderRadius: [0, 3, 3, 0], opacity: .85 } };
        }),
        label: { show: true, position: 'right', fontSize: 10, color: '#5b6b86', formatter: function (p) { return num(p.value, 1); } }
      }]
    });
  }

  function drawSeason(d) {
    var years = d.years;
    var data = d.data;
    // 色阶按本市实际范围自适应，固定量程会让南方城市整片偏绿
    var vals = data.map(function (x) { return x[2]; }).filter(function (v) { return v !== null && !isNaN(v); });
    var lo = vals.length ? Math.floor(Math.min.apply(null, vals) / 10) * 10 : 20;
    var hi = vals.length ? Math.ceil(Math.max.apply(null, vals) / 10) * 10 : 260;
    if (hi - lo < 20) hi = lo + 20;
    render('chartSeason', {
      tooltip: {
        position: 'top',
        formatter: function (p) {
          return years[p.value[1]] + ' 年 ' + (p.value[0] + 1) + ' 月<br/>AQI 均值：' + num(p.value[2], 1);
        }
      },
      grid: { left: 48, right: 18, top: 12, bottom: 46 },
      xAxis: {
        type: 'category', data: d.months.map(function (m) { return m + ' 月'; }),
        splitArea: { show: true }, axisLabel: { fontSize: 10 }, axisTick: { show: false }
      },
      yAxis: {
        type: 'category', data: years.map(String),
        splitArea: { show: true }, axisLabel: { fontSize: 10 }, axisTick: { show: false }
      },
      visualMap: {
        type: 'continuous', min: lo, max: hi,
        calculable: true, orient: 'horizontal', left: 'center', bottom: 0,
        itemWidth: 12, itemHeight: 80, textStyle: { fontSize: 10 },
        inRange: { color: ['#2f9e5b', '#d8d437', '#e8703a', '#b02b3f', '#6e001f'] }
      },
      series: [{
        type: 'heatmap', data: data,
        itemStyle: { borderColor: '#fff', borderWidth: 1 },
        emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,.25)' } }
      }]
    });
  }

  function drawProfile(d) {
    var months = ['1', '2', '3', '4', '5', '6', '7', '8', '9', '10', '11', '12'];
    var dows = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];
    var dowVals = d.dow_profile.map(function (r) { return r.aqi_mean; });
    var dv = dowVals.filter(function (v) { return v !== null && !isNaN(v); });
    // 周内差异通常只有几个 AQI 单位，若坐标从 0 起会全部顶到同一高度，
    // 因此该轴按数据范围收紧（折线图不受「柱状图必须从零起」的约束）。
    var lo = dv.length ? Math.floor((Math.min.apply(null, dv) - 5) / 5) * 5 : 0;
    var hi = dv.length ? Math.ceil((Math.max.apply(null, dv) + 5) / 5) * 5 : 100;
    if (hi - lo < 10) { hi = lo + 10; }

    render('chartProfile', {
      color: ['#1f5fbf', '#d92b2b', '#0f8f86', '#6c4bd4'],
      title: [
        { text: '月份廓线', left: 52, top: 4, textStyle: { fontSize: 11, color: '#6b7a93', fontWeight: 'normal' } },
        { text: '星期廓线', left: '55%', top: 4, textStyle: { fontSize: 11, color: '#6b7a93', fontWeight: 'normal' } }
      ],
      tooltip: { trigger: 'axis' },
      legend: { top: 0, right: 6, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: [
        { left: 52, right: '53%', top: 32, bottom: 26 },
        { left: '55%', right: 30, top: 32, bottom: 26 }
      ],
      xAxis: [
        { type: 'category', gridIndex: 0, data: months.map(function (m) { return m + '月'; }), axisLabel: { fontSize: 10 } },
        { type: 'category', gridIndex: 1, data: dows, axisLabel: { fontSize: 10 } }
      ],
      yAxis: [
        { type: 'value', gridIndex: 0, splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 } },
        {
          type: 'value', gridIndex: 1, min: lo, max: hi,
          splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 }
        }
      ],
      series: [
        { name: 'AQI', type: 'line', xAxisIndex: 0, yAxisIndex: 0, smooth: true, symbolSize: 5, data: d.month_profile.map(function (r) { return r.aqi_mean; }) },
        { name: 'PM2.5', type: 'line', xAxisIndex: 0, yAxisIndex: 0, smooth: true, symbolSize: 5, data: d.month_profile.map(function (r) { return r.pm25_mean; }) },
        { name: 'O3', type: 'line', xAxisIndex: 0, yAxisIndex: 0, smooth: true, symbolSize: 5, data: d.month_profile.map(function (r) { return r.o3_mean; }) },
        { name: 'AQI（周内）', type: 'line', xAxisIndex: 1, yAxisIndex: 1, smooth: true, symbolSize: 6, lineStyle: { width: 2.4 }, data: dowVals }
      ]
    });
  }

  /* ====================== 7. 视图：多区域对比 ====================== */

  var cmpSelected = [];

  // 同一城市在雷达、柱状、趋势三张图里必须用同一个颜色，否则读者会把颜色当成指标而非城市
  function cmpColorMap() {
    var map = {};
    cmpSelected.forEach(function (slug, i) {
      var c = State.cities.filter(function (x) { return x.slug === slug; })[0];
      if (c) map[c.name] = PALETTE[i % PALETTE.length];
    });
    return map;
  }

  function defaultCompare() {
    // 默认对比：郑州、开封、新乡（中原城市群）+ 北京、上海、广州（对照城市）
    var want = ['zhengzhou', 'kaifeng', 'xinxiang', 'beijing', 'shanghai', 'guangzhou'];
    var have = want.filter(function (s) {
      return State.cities.some(function (c) { return c.slug === s; });
    });
    return have.length ? have : State.cities.slice(0, 4).map(function (c) { return c.slug; });
  }

  function fillCmpChips() {
    var wrap = $('#cmpChips');
    var kw = (State.cmpFilter || '').trim();
    var list = State.cities.filter(function (c) {
      if (cmpSelected.indexOf(c.slug) >= 0) return true;   // 已选中的始终显示
      if (!kw) return true;
      return (c.name + c.province_short + c.cluster).indexOf(kw) >= 0;
    });
    wrap.innerHTML = list.map(function (c) {
      var on = cmpSelected.indexOf(c.slug) >= 0 ? ' on' : '';
      return '<button class="chip' + on + '" data-slug="' + c.slug + '" title="' +
        (c.province_short || '') + ' · ' + (c.cluster || '') + '">' + c.name + '</button>';
    }).join('') || '<span class="hint">没有匹配的城市</span>';
    $$('.chip', wrap).forEach(function (b) {
      b.addEventListener('click', function () {
        var s = b.dataset.slug, i = cmpSelected.indexOf(s);
        if (i >= 0) {
          if (cmpSelected.length <= 1) { toast('至少保留一个城市'); return; }
          cmpSelected.splice(i, 1);
        } else {
          if (cmpSelected.length >= 6) { toast('最多同时对比 6 个城市'); return; }
          cmpSelected.push(s);
        }
        renderCompare();
      });
    });
  }

  function renderCompare() {
    if (!cmpSelected.length) cmpSelected = defaultCompare();
    fillCmpChips();

    var rg = readRange('#cmpStart', '#cmpEnd');
    if (!rg) return;
    var rangeQ = '&start=' + encodeURIComponent(rg.start) + '&end=' + encodeURIComponent(rg.end);
    var q = 'cities=' + cmpSelected.join(',') + rangeQ;
    getJSON('/api/compare?' + q).then(function (d) {
      drawRadar(d); drawPollute(d); fillCompareTable(d);
    });
    getJSON('/api/compare/trend?cities=' + cmpSelected.join(',') + rangeQ).then(function (d) {
      State.cmpTrend = d;
      drawCmpTrend();
    });
  }

  function drawRadar(d) {
    if (!d.radar || !d.radar.series.length) {
      render('chartRadar', { title: { text: '暂无数据', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } } });
      return;
    }
    // 各轴按本次对比城市的最大值独立缩放：形状差异即结构差异，绝对值见提示框
    var indicators = d.radar.indicators.map(function (name, i) {
      var mx = 0;
      d.radar.series.forEach(function (s) {
        if (s.value[i] !== null && s.value[i] !== undefined) mx = Math.max(mx, s.value[i]);
      });
      return { name: name, max: Math.max(25, Math.ceil(mx * 1.15 / 5) * 5) };
    });

    render('chartRadar', {
      color: PALETTE,
      tooltip: {
        trigger: 'item',
        formatter: function (p) {
          var lines = ['<b>' + p.name + '</b>（占 GB 3095 二级限值比例）'];
          d.radar.indicators.forEach(function (nm, i) {
            var v = p.value[i];
            lines.push(nm + '：' + (v === null || v === undefined ? '—' : num(v, 1) + '%'));
          });
          return lines.join('<br/>');
        }
      },
      legend: { top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      radar: {
        indicator: indicators, center: ['50%', '56%'], radius: '62%',
        axisName: { fontSize: 11, color: '#3d4c66' },
        splitLine: { lineStyle: { color: '#e8eef8' } },
        splitArea: { areaStyle: { color: ['#fbfcff', '#f5f8fd'] } },
        axisLine: { lineStyle: { color: '#e8eef8' } }
      },
      series: [{
        type: 'radar', symbolSize: 4,
        data: d.radar.series.map(function (s) {
          var col = cmpColorMap()[s.name];
          return {
            name: s.name, value: s.value,
            itemStyle: col ? { color: col } : null,
            lineStyle: col ? { width: 2, color: col } : { width: 2 },
            areaStyle: { opacity: .12 }
          };
        })
      }]
    });
  }

  function drawPollute(d) {
    if (!d.cities.length) {
      render('chartPollute', { title: { text: '暂无数据', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } } });
      return;
    }
    // CO 的单位是 mg/m³，与其余污染物的 μg/m³ 相差两个量级，
    // 同轴显示会把它压成零高度，因此柱状图只画五项，CO 见下方数据表
    var polls = ['pm25_mean', 'pm10_mean', 'no2_mean', 'so2_mean', 'o3_mean'];
    var labels = ['PM2.5', 'PM10', 'NO2', 'SO2', 'O3'];
    render('chartPollute', {
      color: PALETTE,
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' } },
      legend: { top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 48, right: 20, top: 40, bottom: 34 },
      xAxis: { type: 'category', data: labels, axisLabel: { fontSize: 11 } },
      yAxis: {
        type: 'value', name: '浓度（μg/m³）',
        nameTextStyle: { fontSize: 11, color: '#6b7a93' },
        splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 }
      },
      series: d.cities.map(function (c) {
        var col = cmpColorMap()[c.name];
        return {
          name: c.name, type: 'bar', barMaxWidth: 22,
          data: polls.map(function (p) { return c[p]; }),
          itemStyle: { borderRadius: [3, 3, 0, 0], color: col }
        };
      })
    });
  }

  function fillCompareTable(d) {
    var note = d.note || '';
    if (d.mode === 'range' && d.start && d.end) {
      note = '统计时段：' + d.start + ' ~ ' + d.end + '（按日明细聚合，各城有效天数见表）　|　' + note;
    }
    if (d.missing && d.missing.length) {
      var names = d.missing.map(function (s) {
        var c = State.cities.filter(function (x) { return x.slug === s; })[0];
        return c ? c.name : s;
      });
      note = '该年份无数据：' + names.join('、') + '　|　' + note;
    }
    $('#cmpNote').textContent = note;
    var tb = $('#tableCompare tbody');
    if (!d.cities.length) { tb.innerHTML = '<tr><td colspan="13">暂无数据</td></tr>'; return; }
    tb.innerHTML = d.cities.map(function (c) {
      return '<tr>' +
        '<td><b>' + c.name + '</b></td>' +
        '<td>' + (c.cluster || '—') + '</td>' +
        '<td class="num">' + num(c.aqi_mean, 1) + '</td>' +
        '<td class="num">' + num(c.pm25_mean, 1) + '</td>' +
        '<td class="num">' + num(c.pm10_mean, 1) + '</td>' +
        '<td class="num">' + num(c.no2_mean, 1) + '</td>' +
        '<td class="num">' + num(c.so2_mean, 1) + '</td>' +
        '<td class="num">' + num(c.co_mean, 2) + '</td>' +
        '<td class="num">' + num(c.o3_mean, 1) + '</td>' +
        '<td class="num">' + num(c.good_rate, 1) + '%</td>' +
        '<td class="num">' + intFmt(c.heavy_days) + '</td>' +
        '<td class="num">' + (c.pm25_dominant === null ? '—' : num(c.pm25_dominant * 100, 0) + '%') + '</td>' +
        '<td class="num">' + (c.o3_dominant === null ? '—' : num(c.o3_dominant * 100, 0) + '%') + '</td>' +
        '</tr>';
    }).join('');
  }

  function drawCmpTrend() {
    var d = State.cmpTrend;
    if (!d || !d.series.length) return;
    var key = ($('#cmpMetric') && $('#cmpMetric').value) || 'aqi';
    var monthly = d.granularity === 'month';
    var label = monthly
      ? { aqi: 'AQI 月均值', pm25: 'PM2.5 月均值（μg/m³）', o3: 'O3 月均值（μg/m³）' }[key]
      : { aqi: 'AQI 年均值', pm25: 'PM2.5 年均值（μg/m³）', o3: 'O3 年均值（μg/m³）' }[key];
    // 单指标 + 多城市：图例只保留城市维度，避免 12 条线挤在一起
    var series = d.series.slice().sort(function (a, b) {
      var av = a[key].filter(function (v) { return v !== null; });
      var bv = b[key].filter(function (v) { return v !== null; });
      return (bv[bv.length - 1] || 0) - (av[av.length - 1] || 0);
    });
    render('chartCmpTrend', {
      color: PALETTE,
      tooltip: { trigger: 'axis', valueFormatter: function (v) { return num(v, 1); } },
      legend: { top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 50, right: 24, top: 40, bottom: 26 },
      xAxis: {
        type: 'category', data: d.years, boundaryGap: false,
        axisLabel: { fontSize: 10, rotate: d.years.length > 16 ? 30 : 0 }
      },
      yAxis: {
        type: 'value', name: label,
        nameTextStyle: { fontSize: 11, color: '#6b7a93', padding: [0, 0, 6, 0] },
        splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 }
      },
      series: series.map(function (s) {
        var col = cmpColorMap()[s.name];
        return {
          name: s.name, type: 'line', data: s[key],
          smooth: .22, symbol: 'circle', symbolSize: 5, connectNulls: true,
          itemStyle: col ? { color: col } : null,
          lineStyle: col ? { width: 2.2, color: col } : { width: 2.2 },
          emphasis: { focus: 'series' }
        };
      })
    });
  }

  /* ====================== 8. 视图：污染过程 ====================== */

  function renderEpisodes() {
    var slug = $('#epCity').value || '';
    var year = $('#epYear').value || '';
    var minDays = $('#epMin').value;
    var q = 'city=' + encodeURIComponent(slug) + '&year=' + encodeURIComponent(year) + '&min_days=' + minDays;

    getJSON('/api/episodes?' + q).then(function (d) {
      $('#epHint').textContent = d.definition + '（' + d.region + '）';
      drawEpisodeTimeline(d, $('#epYear').value);
      drawEpStat(d);
      drawSync(d);

      // 首要污染物构成
      if (d.primary_mix && d.primary_mix.length) {
        $('#epMix').textContent = '首要污染物构成：' + d.primary_mix.map(function (m) {
          return m.primary_label + ' ' + m.n + ' 次';
        }).join('　·　');
      } else {
        $('#epMix').textContent = '';
      }

      var tb = $('#tableEpisodes tbody');
      if (!d.events.length) { tb.innerHTML = '<tr><td colspan="10">该条件下没有识别到污染过程</td></tr>'; return; }
      tb.innerHTML = d.events.slice(0, 200).map(function (e) {
        return '<tr>' +
          '<td>' + e.name + '</td>' +
          '<td>' + e.start_date + '</td>' +
          '<td>' + e.end_date + '</td>' +
          '<td class="num">' + e.days + '</td>' +
          '<td class="num"><b>' + e.peak_aqi + '</b></td>' +
          '<td>' + e.peak_date + '</td>' +
          '<td>' + gradeTag(e.peak_level) + '</td>' +
          '<td class="num">' + num(e.mean_aqi, 1) + '</td>' +
          '<td>' + (e.primary_label || '—') + '</td>' +
          '<td class="num">' + e.heavy_days + '</td>' +
          '</tr>';
      }).join('');
    });
  }

  function drawEpisodeTimeline(d, year) {
    // 污染过程的峰值等级一定是「轻度污染」及以上，去掉优/良两行可省出一半高度
    var LEVELS = GRADE_NAMES.slice(2);
    var COLORS = GRADE_COLORS.slice(2);
    var evs = d.events.slice().sort(function (a, b) {
      return new Date(a.start_date) - new Date(b.start_date);
    });
    if (!evs.length) {
      render('chartEpisode', {
        title: { text: '该条件下没有识别到污染过程', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } }
      });
      return;
    }
    var rows = evs.map(function (e) {
      var gi = LEVELS.indexOf(e.peak_level);
      gi = gi < 0 ? 0 : gi;
      return {
        value: [new Date(e.start_date).getTime(), new Date(e.end_date).getTime(),
                gi, e.days, e.peak_aqi, e.name],
        itemStyle: { color: COLORS[gi] }
      };
    });

    function renderItem(params, api) {
      var s = api.coord([api.value(0), api.value(2)]);
      var e = api.coord([api.value(1), api.value(2)]);
      var h = Math.max(8, api.size([0, 1])[1] * 0.5);
      var w = Math.max(e[0] - s[0], 3);
      return {
        type: 'rect',
        shape: { x: s[0], y: s[1] - h / 2, width: w, height: h, r: 2 },
        style: api.style({ opacity: .9 }),
        emphasis: { style: { opacity: 1, shadowBlur: 6, shadowColor: 'rgba(0,0,0,.2)' } }
      };
    }

    // 选定年份时把时间窗直接对准该年；否则默认显示最近的年份段，
    // 十几年全展开时每个过程只有几个像素宽，会退化成条形码而看不出持续天数。
    var inside = { type: 'inside', xAxisIndex: 0 };
    var slider = {
      type: 'slider', xAxisIndex: 0, height: 14, bottom: 8,
      borderColor: '#e4eaf3', textStyle: { fontSize: 9 }
    };
    if (year) {
      var y0 = new Date(Number(year), 0, 1).getTime();
      var y1 = new Date(Number(year), 11, 31).getTime();
      inside.startValue = y0; inside.endValue = y1;
      slider.startValue = y0; slider.endValue = y1;
    } else {
      inside.start = 62; inside.end = 100;
      slider.start = 62; slider.end = 100;
    }

    render('chartEpisode', {
      tooltip: {
        formatter: function (p) {
          if (!p.data || !p.data.value) return '';
          var v = p.data.value;
          return '<b>' + v[5] + '</b><br/>' +
            '起止：' + new Date(v[0]).toISOString().slice(0, 10) + ' ~ ' +
            new Date(v[1]).toISOString().slice(0, 10) + '<br/>' +
            '持续：' + v[3] + ' 天　峰值：' + v[4] + '（' + LEVELS[v[2]] + '）';
        }
      },
      grid: { left: 78, right: 24, top: 16, bottom: 44 },
      xAxis: { type: 'time', axisLabel: { fontSize: 10 }, splitLine: { show: false } },
      yAxis: {
        type: 'category', data: LEVELS,
        axisLabel: { fontSize: 10 }, axisTick: { show: false },
        splitLine: { lineStyle: { color: '#f2f6fc' } }
      },
      dataZoom: [inside, slider],
      series: [{ type: 'custom', renderItem: renderItem, encode: { x: [0, 1], y: 2 }, data: rows }]
    });
  }

  function drawEpStat(d) {
    var s = d.year_stats || [];
    render('chartEpStat', {
      color: ['#1f5fbf', '#d98218'],
      tooltip: { trigger: 'axis' },
      legend: { top: 0, itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 46, right: 48, top: 40, bottom: 26 },
      xAxis: { type: 'category', data: s.map(function (x) { return x.year; }), axisLabel: { fontSize: 10 } },
      yAxis: [
        { type: 'value', name: '次数', nameTextStyle: { fontSize: 10, color: '#6b7a93' }, splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 } },
        { type: 'value', name: '峰值 AQI', nameTextStyle: { fontSize: 10, color: '#6b7a93' }, splitLine: { show: false }, axisLabel: { fontSize: 10 } }
      ],
      series: [
        { name: '过程次数', type: 'bar', barMaxWidth: 18, data: s.map(function (x) { return x.count; }), itemStyle: { borderRadius: [3, 3, 0, 0] } },
        { name: '峰值 AQI', type: 'line', yAxisIndex: 1, smooth: true, symbolSize: 5, data: s.map(function (x) { return x.peak_aqi; }) }
      ]
    });
  }

  function drawSync(d) {
    var series = d.sync || [];
    if (!series.length) {
      render('chartSync', {
        title: { text: '暂无数据', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } }
      });
      return;
    }
    // 按月聚合：逐日序列在十余年上有四千多个点，画出来是一堵墙，看不出季节规律
    render('chartSync', {
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          var p = ps[0];
          var row = series[p.dataIndex] || {};
          return p.axisValue + '<br/>平均超标城市数：' + num(p.value, 2) +
            '<br/>当月最多：' + (row.max_count === undefined ? '—' : row.max_count) + ' 个' +
            '<br/>超标天数：' + (row.days === undefined ? '—' : row.days) + ' 天';
        }
      },
      grid: { left: 48, right: 24, top: 22, bottom: 46 },
      xAxis: {
        type: 'category', data: series.map(function (x) { return x.ym; }),
        axisLabel: { fontSize: 9, interval: Math.ceil(series.length / 9) },
        splitLine: { show: false }
      },
      yAxis: {
        type: 'value', name: '超标城市数',
        nameTextStyle: { fontSize: 10, color: '#6b7a93' },
        minInterval: 1, splitLine: { lineStyle: { color: '#eef2f8' } },
        axisLabel: { fontSize: 10 }
      },
      dataZoom: [{ type: 'inside' }],
      series: [{
        name: '平均超标城市数', type: 'line', smooth: .25, symbol: 'none',
        lineStyle: { width: 1.8, color: '#d98218' },
        areaStyle: { color: 'rgba(217,130,24,.18)' },
        data: series.map(function (x) { return x.avg_count; })
      }]
    });
  }

  /* ====================== 9. 视图：智能预测 ====================== */

  function renderForecast() {
    var slug = $('#fcCity').value || '';
    if (!slug) return;
    getJSON('/api/forecast?city=' + slug).then(function (d) {
      $('#fcHint').textContent = d.model ? ('外推模型：' + d.model + '　' + d.note) : '该城市尚未完成模型训练';
      var staleEl = document.getElementById('fcStale');
      if (staleEl) {
        if (d.stale) {
          staleEl.style.display = 'block';
          staleEl.innerHTML = '<b>预测模型已过期。</b>数据已更新至 ' + d.data_end +
            '，但当前模型只训练到 ' + d.model_data_end + '；原预测日期已落入历史期。' +
            '请点击右上角「重新训练模型」（约 25 分钟，后台运行，期间可正常浏览其他页面）。';
        } else {
          staleEl.style.display = 'none';
        }
      }
      drawForecast(d);
      drawImportance(d);
      drawLevelError(d);
      drawModelChart(d);
      drawBacktest(d);
      fillMetricTable(d);
    });
  }

  /* 特征名 -> 中文标签（与 train_models.make_design 的列名一一对应） */
  function featLabel(f) {
    var m = {
      aqi_lag1: '前 1 天 AQI', aqi_lag2: '前 2 天 AQI', aqi_lag3: '前 3 天 AQI',
      aqi_lag4: '前 4 天 AQI', aqi_lag5: '前 5 天 AQI', aqi_lag6: '前 6 天 AQI',
      aqi_lag7: '前 7 天 AQI',
      aqi_roll7_mean: '7 日均值', aqi_roll7_std: '7 日标准差',
      aqi_roll30_mean: '30 日均值', aqi_roll30_std: '30 日标准差',
      aqi_roll90_mean: '90 日均值',
      month: '月份', dow: '星期', doy: '年内日序',
      sin1: '年周期 sin', cos1: '年周期 cos', sin2: '半年周期 sin', cos2: '半年周期 cos',
      pm25_lag1: '前 1 天 PM2.5', pm10_lag1: '前 1 天 PM10', no2_lag1: '前 1 天 NO2',
      so2_lag1: '前 1 天 SO2', co_lag1: '前 1 天 CO', o3_lag1: '前 1 天 O3',
      year_idx: '年份趋势', clim_month: '同月气候态', clim_gap: '距平（当前−气候态）'
    };
    return m[f] || f;
  }

  function drawImportance(d) {
    var imp = (d.importance || []).slice(0, 12).slice().reverse();
    if (!imp.length) {
      render('chartImportance', {
        title: { text: '暂无特征重要性结果', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } }
      });
      return;
    }
    render('chartImportance', {
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: function (ps) {
          var i = imp[ps[0].dataIndex];
          return '<b>' + featLabel(i.feature) + '</b><br/>' +
            '打乱后 MAE 上升 ' + num(i.importance, 2) + '（±' + num(i.importance_std, 2) + '）<br/>' +
            '特征原名：' + i.feature;
        }
      },
      grid: { left: 118, right: 48, top: 10, bottom: 24 },
      xAxis: { type: 'value', axisLabel: { fontSize: 10 }, splitLine: { lineStyle: { color: '#eef2f8' } } },
      yAxis: { type: 'category', data: imp.map(function (r) { return featLabel(r.feature); }), axisLabel: { fontSize: 10 }, axisTick: { show: false } },
      series: [{
        type: 'bar', barMaxWidth: 16,
        data: imp.map(function (r) {
          return { value: r.importance, itemStyle: { color: '#1f5fbf', borderRadius: [0, 3, 3, 0], opacity: .88 } };
        }),
        label: { show: true, position: 'right', fontSize: 10, color: '#5b6b86', formatter: function (p) { return num(p.value, 1); } }
      }]
    });
  }

  function drawLevelError(d) {
    var rows = d.level_errors || [];
    var grades = ['优', '良', '轻度污染', '中度污染', '重度污染', '严重污染'];
    if (!rows.length) {
      render('chartLevelError', {
        title: { text: '暂无分层误差结果', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } }
      });
      return;
    }
    var idx = {};
    rows.forEach(function (r) { idx[r.horizon + '|' + r.level] = r; });
    var present = grades.filter(function (g) { return rows.some(function (r) { return r.level === g; }); });

    render('chartLevelError', {
      color: ['#1f5fbf', '#d98218', '#0f8f86'],
      tooltip: {
        trigger: 'axis', axisPointer: { type: 'shadow' },
        formatter: function (ps) {
          var g = ps[0].name;
          var out = ['<b>' + g + '</b>'];
          ps.forEach(function (p) {
            var r = idx[p.seriesName.replace(' 天', '') + '|' + g];
            if (!r) return;
            out.push(p.marker + p.seriesName + ' MAPE ' + num(r.mape, 1) + '%　MAE ' + num(r.mae, 1) +
              '　偏差 ' + num(r.bias, 1) + '　样本 ' + r.n);
          });
          return out.join('<br/>');
        }
      },
      legend: { top: 0, data: ['1 天', '3 天', '7 天'], itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 48, right: 20, top: 34, bottom: 30 },
      xAxis: { type: 'category', data: present, axisLabel: { fontSize: 10 } },
      yAxis: { type: 'value', name: 'MAPE %', nameTextStyle: { fontSize: 10, color: '#6b7a93' }, splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 } },
      series: [1, 3, 7].map(function (h) {
        return {
          name: h + ' 天', type: 'bar', barMaxWidth: 18,
          data: present.map(function (g) { var r = idx[h + '|' + g]; return r ? r.mape : null; }),
          itemStyle: { borderRadius: [3, 3, 0, 0] }
        };
      })
    });
  }

  function drawForecast(d) {
    if (d.stale) {
      var hist0 = d.history || [];
      render('chartForecast', {
        title: {
          text: '预测模型已过期，等待重新训练',
          subtext: '数据已更新至 ' + d.data_end + ' ｜ 模型数据截至 ' + d.model_data_end,
          left: 'center', top: '40%', textAlign: 'center',
          backgroundColor: 'rgba(255,255,255,.9)', borderRadius: 8, padding: [8, 14],
          textStyle: { fontSize: 15, color: '#8a4b00', fontWeight: 'normal' },
          subtextStyle: { fontSize: 11.5, color: '#a06a20' }
        },
        tooltip: { trigger: 'axis' },
        grid: { left: 48, right: 26, top: 30, bottom: 40 },
        xAxis: { type: 'category', data: hist0.map(function (h) { return h.date; }), boundaryGap: false,
                 axisLabel: { fontSize: 10, interval: Math.ceil(hist0.length / 10) } },
        yAxis: { type: 'value', name: 'AQI', splitLine: { lineStyle: { color: '#eef2f8' } } },
        series: [{ name: '历史 AQI', type: 'line', data: hist0.map(function (h) { return h.aqi; }),
                   smooth: .2, symbol: 'none', lineStyle: { width: 1.8, color: '#8497b8' } }]
      });
      return;
    }
    if (!d.forecast.length) {
      render('chartForecast', {
        title: { text: '该城市暂无预测结果，请先运行 scripts/train_models.py', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } }
      });
      return;
    }
    var hist = d.history || [];
    var fc = d.forecast || [];
    var xs = hist.map(function (h) { return h.date; }).concat(fc.map(function (f) { return f.target_date; }));
    var j = hist.length - 1;
    var lastVal = hist.length ? hist[hist.length - 1].aqi : null;

    var histArr = hist.map(function (h) { return h.aqi; }).concat(fc.map(function () { return null; }));
    var fcArr = [], loArr = [], bandArr = [];
    for (var i = 0; i < xs.length; i++) {
      if (i < j) { fcArr.push(null); loArr.push(null); bandArr.push(null); }
      else if (i === j) { fcArr.push(lastVal); loArr.push(lastVal); bandArr.push(0); }
      else {
        var f = fc[i - hist.length];
        fcArr.push(f.yhat);
        loArr.push(f.lo);
        bandArr.push(Math.max(0, f.hi - f.lo));
      }
    }

    render('chartForecast', {
      color: ['#8497b8', '#d92b2b'],
      tooltip: {
        trigger: 'axis',
        formatter: function (ps) {
          var out = [ps[0].axisValue];
          ps.forEach(function (p) {
            if (p.seriesName === '区间下界' || p.seriesName === '置信区间' || p.seriesName === '历史 AQI') return;
            out.push(p.marker + p.seriesName + '：' + num(p.value, 1));
          });
          return out.join('<br/>');
        }
      },
      legend: { top: 0, data: ['历史 AQI', '预测 AQI'], itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 48, right: 26, top: 40, bottom: 40 },
      xAxis: {
        type: 'category', data: xs, boundaryGap: false,
        axisLabel: { fontSize: 10, interval: Math.ceil(xs.length / 10) }
      },
      yAxis: { type: 'value', name: 'AQI', nameTextStyle: { fontSize: 11, color: '#6b7a93' }, splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 } },
      series: [
        { name: '区间下界', type: 'line', stack: 'band', data: loArr, lineStyle: { opacity: 0 }, symbol: 'none', areaStyle: { opacity: 0 }, silent: true, tooltip: { show: false } },
        { name: '置信区间', type: 'line', stack: 'band', data: bandArr, lineStyle: { opacity: 0 }, symbol: 'none', areaStyle: { color: 'rgba(217,43,43,.13)' }, silent: true, tooltip: { show: false } },
        {
          name: '历史 AQI', type: 'line', data: histArr, smooth: .2, symbol: 'none',
          lineStyle: { width: 1.8, color: '#8497b8' },
          // 标出预测区起点，让 7 天外推段一眼可辨
          markLine: {
            silent: true, symbol: 'none',
            lineStyle: { color: '#d92b2b', type: 'dashed', width: 1 },
            label: { formatter: '预测起始', fontSize: 10, color: '#d92b2b', position: 'insideEndTop', rotate: 0 },
            data: [{ xAxis: hist.length - 1 }]
          }
        },
        { name: '预测 AQI', type: 'line', data: fcArr, smooth: .2, symbol: 'circle', symbolSize: 7, lineStyle: { width: 2.4, color: '#d92b2b' }, itemStyle: { color: '#d92b2b' } }
      ]
    });
  }

  function drawModelChart(d) {
    if (!d.metrics.length) return;
    var models = [], map = {};
    d.metrics.forEach(function (m) {
      if (!map[m.model]) { map[m.model] = {}; models.push(m.model); }
      map[m.model][m.horizon] = m.mape;
    });
    // 按 1 天窗口 MAPE 排序
    models.sort(function (a, b) { return (map[a][1] || 999) - (map[b][1] || 999); });
    render('chartModel', {
      color: ['#1f5fbf', '#d98218', '#0f8f86'],
      tooltip: { trigger: 'axis', axisPointer: { type: 'shadow' }, valueFormatter: function (v) { return num(v, 2) + '%'; } },
      legend: { top: 0, data: ['1 天', '3 天', '7 天'], itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 46, right: 20, top: 40, bottom: 54 },
      xAxis: {
        type: 'category', data: models,
        axisLabel: { fontSize: 10, interval: 0, rotate: models.length > 4 ? 18 : 0 }
      },
      yAxis: { type: 'value', name: 'MAPE %', nameTextStyle: { fontSize: 10, color: '#6b7a93' }, splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 } },
      series: [1, 3, 7].map(function (h) {
        return {
          name: h + ' 天', type: 'bar', barMaxWidth: 16,
          data: models.map(function (m) { return map[m][h]; }),
          itemStyle: { borderRadius: [3, 3, 0, 0] }
        };
      })
    });
  }

  function drawBacktest(d) {
    var bt = d.backtest || [];
    if (!bt.length) {
      render('chartBacktest', {
        title: { text: '暂无回测数据', left: 'center', top: 'middle', textStyle: { fontSize: 13, color: '#93a0b5' } }
      });
      return;
    }
    $('#btHint').textContent = '模型 ' + d.model + ' · 最近 12 个月 · 次日预测';
    var step = Math.max(1, Math.ceil(bt.length / 260));
    var sub = bt.filter(function (_, i) { return i % step === 0; });
    render('chartBacktest', {
      color: ['#1f5fbf', '#d92b2b'],
      tooltip: { trigger: 'axis' },
      legend: { top: 0, data: ['实际 AQI', '预测 AQI'], itemWidth: 12, itemHeight: 8, textStyle: { fontSize: 11 } },
      grid: { left: 44, right: 20, top: 40, bottom: 26 },
      xAxis: { type: 'category', data: sub.map(function (r) { return r.date; }), boundaryGap: false, axisLabel: { fontSize: 9, interval: Math.ceil(sub.length / 6) } },
      yAxis: { type: 'value', splitLine: { lineStyle: { color: '#eef2f8' } }, axisLabel: { fontSize: 10 } },
      series: [
        { name: '实际 AQI', type: 'line', data: sub.map(function (r) { return r.actual; }), symbol: 'none', lineStyle: { width: 1.8 }, smooth: .2 },
        { name: '预测 AQI', type: 'line', data: sub.map(function (r) { return r.pred; }), symbol: 'none', lineStyle: { width: 1.4, type: 'dashed' }, smooth: .2 }
      ]
    });
  }

  function fillMetricTable(d) {
    var tb = $('#tableModel tbody');
    if (!d.metrics.length) { tb.innerHTML = '<tr><td colspan="7">暂无模型结果</td></tr>'; return; }
    var sorted = d.metrics.slice().sort(function (a, b) {
      return a.horizon - b.horizon || a.mape - b.mape;
    });
    tb.innerHTML = sorted.map(function (m) {
      var isBest = d.best[String(m.horizon)] && d.best[String(m.horizon)].model === m.model;
      return '<tr>' +
        '<td>' + (isBest ? '<b>' + m.model + '</b> <span class="tag" style="background:#1f8a4c">最优</span>' : m.model) + '</td>' +
        '<td class="num">' + m.horizon + ' 天</td>' +
        '<td class="num">' + num(m.rmse, 2) + '</td>' +
        '<td class="num">' + num(m.mae, 2) + '</td>' +
        '<td class="num">' + num(m.mape, 2) + '%</td>' +
        '<td class="num">' + intFmt(m.n_test) + '</td>' +
        '<td>' + (m.test_start || '') + ' ~ ' + (m.test_end || '') + '</td>' +
        '</tr>';
    }).join('');
  }

  /* ====================== 10. 报告页：官方公报交叉校验 ====================== */

  var VAL_LABEL = { pm25: 'PM2.5 年均浓度', good_rate: '优良天数比例', heavy_rate: '重污染天数比例' };

  function renderReport() {
    getJSON('/api/validation').then(function (d) {
      var tb = $('#tableValidation tbody');
      if (!tb) return;
      if (!d.rows || !d.rows.length) {
        tb.innerHTML = '<tr><td colspan="6">暂无校验结果，请先运行 scripts/validate_official.py</td></tr>';
        return;
      }
      tb.innerHTML = d.rows.map(function (r) {
        var ok = r.verdict === '一致';
        var diff = r.diff === null ? '—' : ((r.diff > 0 ? '+' : '') + r.diff);
        return '<tr>' +
          '<td>' + r.year + '</td>' +
          '<td>' + (VAL_LABEL[r.metric] || r.metric) + '</td>' +
          '<td class="num">' + r.official + ' ' + r.unit + '</td>' +
          '<td class="num">' + (r.mine === null ? '—' : r.mine + ' ' + r.unit) + '</td>' +
          '<td class="num">' + diff + '</td>' +
          '<td>' + (ok ? '<span class="tag" style="background:#1f8a4c">一致</span>'
                       : '<span class="tag" style="background:#d98218">' + r.verdict + '</span>') + '</td>' +
          '</tr>';
      }).join('');
      var foot = document.getElementById('valFoot');
      if (foot) {
        foot.textContent = '一致 ' + (d.ok || 0) + ' / ' + (d.total || 0) +
          ' 项。差异集中在优良天数比例：公报中臭氧贡献约 45.3% 的超标天，而本数据集 O3 列明显偏低，详见系统说明「数据局限」。';
      }
    });
  }

  /* ====================== 11. 导航与初始化 ====================== */

  function switchView(name) {
    if (!VIEW_META[name]) name = 'overview';
    State.view = name;
    $$('.nav-item').forEach(function (b) {
      b.classList.toggle('active', b.dataset.view === name);
    });
    $$('.view').forEach(function (v) {
      v.classList.toggle('active', v.id === 'view-' + name);
    });
    // 哈希路由：便于为每个模块生成直达链接（也可用于答辩演示顺序编排）
    if (location.hash !== '#' + name) {
      history.replaceState(null, '', '#' + name);
    }
    var m = VIEW_META[name] || ['', ''];
    $('#pageTitle').textContent = m[0];
    $('#pageDesc').textContent = m[1];

    // 视图显示后容器才有尺寸，此时再渲染图表
    requestAnimationFrame(function () {
      try {
        if (name === 'overview') renderOverview();
        else if (name === 'pattern') renderPattern();
        else if (name === 'compare') renderCompare();
        else if (name === 'episodes') renderEpisodes();
        else if (name === 'forecast') renderForecast();
        else if (name === 'report') renderReport();
      } catch (e) {
        reportError('渲染失败(' + name + ')：' + (e && e.stack || e));
        toast('渲染失败：' + (e && e.message));
      }
      setTimeout(resizeAll, 60);
    });
  }

  function initTopMeta(m) {
    var meta = m.meta || {};
    $('#globalMeta').innerHTML =
      '<div class="meta-item"><span>城市</span><b>' + m.cities.length + '</b></div>' +
      '<div class="meta-item"><span>记录</span><b>' + intFmt(Number(meta.rows || 0)) + '</b></div>' +
      '<div class="meta-item"><span>数据截至</span><b>' + (meta.global_end || '—') + '</b></div>';
  }

  /* ---------------- 数据更新任务（新增） ---------------- */
  function updUI(st, show) {
    var panel = document.getElementById('updatePanel');
    if (!panel || !st) return;
    if (st.state === 'idle') { panel.classList.remove('show'); return; }
    if (show === false && st.state !== 'running') return;
    panel.classList.add('show');
    $('#upStage').textContent = st.stage_label || '处理中…';
    var pct = 0;
    if (st.state === 'done') pct = 100;
    else if (st.total > 0) pct = Math.min(100, Math.round(st.progress / st.total * 100));
    $('#upFill').style.width = pct + '%';
    var msg = st.message || '';
    if (st.state === 'running' && st.total > 0) {
      msg = st.progress + ' / ' + st.total + ' ' + (st.unit || '') + '　' + msg;
    }
    if (st.state === 'error') msg = '<span style="color:#b3201f">' + msg + '</span>';
    $('#upMsg').innerHTML = msg;
    var logs = (st.log || []).slice(-8);
    $('#upLog').textContent = logs.join('\n');
    $('#upLog').scrollTop = $('#upLog').scrollHeight;
    var b = $('#btnUpdate');
    if (b) {
      b.textContent = st.state === 'running' ? '更新中…' : '更新数据';
      b.classList.toggle('running', st.state === 'running');
    }
  }

  function refreshAfterUpdate(st) {
    var oldStart = State.dataStart, oldEnd = State.dataEnd;
    getJSON('/api/meta').then(function (m) {
      State.meta = m;
      State.cities = m.cities || [];
      State.years = m.years || [];
      initTopMeta(m);
      State.dataStart = (m.meta && m.meta.global_start) || '';
      State.dataEnd = (m.meta && m.meta.global_end) || '';
      ['#patStart', '#patEnd', '#cmpStart', '#cmpEnd'].forEach(function (sel) {
        var el = $(sel); if (el) { el.min = State.dataStart; el.max = State.dataEnd; }
      });
      // 若用户原本选到旧数据末端，则跟着扩展到新末端；默认「今年以来」跨年时起点也跟到新年度
      var oldBoundary = oldEnd.slice(0, 4) + '-01-01';
      var newBoundary = State.dataEnd.slice(0, 4) + '-01-01';
      if ($('#patEnd').value === oldEnd) {
        $('#patEnd').value = State.dataEnd;
        if ($('#patStart').value === oldBoundary) $('#patStart').value = newBoundary;
      }
      if ($('#cmpEnd').value === oldEnd) {
        $('#cmpEnd').value = State.dataEnd;
        if ($('#cmpStart').value === oldBoundary) $('#cmpStart').value = newBoundary;
      }
      State.dataHandledEnd = State.dataEnd;
      switchView(State.view || 'overview');
      if (st && st.state === 'done') toast('数据更新完成：' + (st.message || ''));
    });
  }

  function pollUpdate() {
    if (State.updPoll) clearTimeout(State.updPoll);
    fetch('/api/update/status', { cache: 'no-store' })
      .then(function (r) { return r.json(); })
      .then(function (st) {
        State.updStatus = st;
        updUI(st, true);
        if (State.dataEnd && st.data_end && st.data_end !== State.dataHandledEnd) {
          State.dataHandledEnd = st.data_end;
          refreshAfterUpdate(st);
        }
        if (st.state === 'done' && State.updHandledJob !== st.job_id) {
          State.updHandledJob = st.job_id;
          refreshAfterUpdate(st);
        }
        if (st.state === 'running') {
          State.updPoll = setTimeout(pollUpdate, 2000);
        } else if (st.state === 'error') {
          toast(st.message || '更新失败');
        }
      })
      .catch(function (e) {
        State.updPoll = setTimeout(pollUpdate, 4000);
      });
  }

  function startUpdate(mode) {
    if (State.updStatus && State.updStatus.state === 'running') {
      updUI(State.updStatus, true); pollUpdate(); return;
    }
    State.updDataHandledEnd = State.dataEnd;
    State.updHandledJob = null;
    fetch('/api/update/start', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode: mode })
    }).then(function (r) { return r.json().then(function (d) { return { status: r.status, data: d }; }); })
      .then(function (res) {
        if (!res.data.ok) {
          toast(res.data.error || '启动更新失败');
          if (res.data.status) { State.updStatus = res.data.status; updUI(res.data.status, true); }
          if (res.data.status && res.data.status.state === 'running') pollUpdate();
          return;
        }
        State.updStatus = res.data.status;
        updUI(res.data.status, true);
        pollUpdate();
        toast(mode === 'train' ? '已开始重新训练模型（后台运行，约 25 分钟）'
          : '已开始更新数据：抓取 → 重建库 → 重训模型；期间可正常浏览');
      })
      .catch(function (e) { toast('启动更新失败：' + e.message); });
  }

  function init() {
    getJSON('/api/meta').then(function (m) {
      State.meta = m;
      State.cities = m.cities || [];
      State.years = m.years || [];
      initTopMeta(m);

      // 污染过程仍按年份筛选（空格表示全时段）
      var yearOpts = [{ v: '', t: '全时段' }].concat(m.years.map(function (y) {
        return { v: String(y), t: y + ' 年' };
      }));
      fillSelect($('#epYear'), yearOpts, 'v', 't');

      // 日期区间控件（新增）：时空格局默认“今年以来”，多区域对比默认“最近 12 个月”
      State.dataStart = (m.meta && m.meta.global_start) || '';
      State.dataEnd = (m.meta && m.meta.global_end) || '';
      State.dataHandledEnd = State.dataEnd;
      ['#patStart', '#patEnd', '#cmpStart', '#cmpEnd'].forEach(function (sel) {
        var el = $(sel);
        el.min = State.dataStart; el.max = State.dataEnd;
      });
      $('#patStart').value = State.dataEnd.slice(0, 4) + '-01-01';
      $('#patEnd').value = State.dataEnd;
      $('#cmpStart').value = State.dataEnd.slice(0, 4) + '-01-01';
      $('#cmpEnd').value = State.dataEnd;

      var cityList = m.cities.map(function (c) { return { slug: c.slug, name: c.name }; });
      fillSelect($('#patCity'), cityList, 'slug', 'name');
      fillSelect($('#epCity'), cityList, 'slug', 'name');
      fillSelect($('#fcCity'), cityList, 'slug', 'name');
      // 默认选中郑州（若能找到）
      ['#patCity', '#epCity', '#fcCity'].forEach(function (s) {
        var el = $(s);
        var zz = cityList.filter(function (c) { return c.slug === 'zhengzhou'; })[0];
        if (zz) el.value = zz.slug;
      });

      // 事件绑定
      $$('.nav-item').forEach(function (b) {
        b.addEventListener('click', function () { switchView(b.dataset.view); });
      });
      ['#patStart', '#patEnd'].forEach(function (sel) {
        $(sel).addEventListener('change', renderPattern);
      });
      $('#patApply').addEventListener('click', renderPattern);
      $('#patPreset').addEventListener('change', function () {
        if (!this.value) return;
        var r = presetRange(this.value);
        $('#patStart').value = r.start; $('#patEnd').value = r.end;
        this.value = '';
        renderPattern();
      });
      $('#patMetric').addEventListener('change', renderPattern);
      $('#patGroup').addEventListener('change', renderPattern);
      $('#patCity').addEventListener('change', renderPattern);
      ['#cmpStart', '#cmpEnd'].forEach(function (sel) {
        $(sel).addEventListener('change', renderCompare);
      });
      $('#cmpApply').addEventListener('click', renderCompare);
      $('#cmpPreset').addEventListener('change', function () {
        if (!this.value) return;
        var r = presetRange(this.value);
        $('#cmpStart').value = r.start; $('#cmpEnd').value = r.end;
        this.value = '';
        renderCompare();
      });
      $('#cmpMetric').addEventListener('change', drawCmpTrend);
      $('#cmpReset').addEventListener('click', function () {
        State.cmpFilter = '';
        var s = $('#cmpSearch'); if (s) s.value = '';
        cmpSelected = defaultCompare();
        var r = presetRange('thisyear');
        $('#cmpStart').value = r.start; $('#cmpEnd').value = r.end;
        renderCompare();
      });
      var cmpSearch = $('#cmpSearch');
      if (cmpSearch) {
        cmpSearch.addEventListener('input', function () {
          State.cmpFilter = cmpSearch.value;
          fillCmpChips();
        });
      }
      $('#epCity').addEventListener('change', renderEpisodes);
      $('#epYear').addEventListener('change', renderEpisodes);
      $('#epMin').addEventListener('change', renderEpisodes);
      $('#fcCity').addEventListener('change', renderForecast);
      $('#btnUpdate').addEventListener('click', function () { startUpdate('full'); });
      $('#btnRetrain').addEventListener('click', function () { startUpdate('train'); });
      $('#upClose').addEventListener('click', function () {
        $('#updatePanel').classList.remove('show');
      });
      // 打开页面时若后台已有更新任务在跑，恢复进度面板与轮询
      fetch('/api/update/status', { cache: 'no-store' }).then(function (r) { return r.json(); })
        .then(function (st) {
          State.updStatus = st;
          if (st.state === 'running') { updUI(st, true); pollUpdate(); }
        }).catch(function () {});

      window.addEventListener('hashchange', function () {
        var h = (location.hash || '').replace('#', '');
        if (h && h !== State.view) switchView(h);
      });

      var hash = (location.hash || '').replace('#', '');
      switchView(VIEW_META[hash] ? hash : 'overview');
    });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
