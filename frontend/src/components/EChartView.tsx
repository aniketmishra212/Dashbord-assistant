import React, { useEffect, useImperativeHandle, useRef } from 'react';
import * as echarts from 'echarts';
import type { WidgetType } from '../types';
import { formatMetricValue } from '../lib/api';

const PALETTE = ['#0ea5e9', '#10b981', '#f59e0b', '#3b82f6', '#14b8a6', '#f43f5e', '#84cc16', '#94a3b8'];

export interface EChartViewHandle {
  exportPng: (title?: string) => void;
}

interface EChartViewProps {
  widgetType: WidgetType;
  data: any;
  isDark: boolean;
  valueFormat?: string;
  horizontal?: boolean;
  onPointClick?: (dimensionValue: string) => void;
}

export const EChartView = React.forwardRef<EChartViewHandle, EChartViewProps>(
  ({ widgetType, data, isDark, valueFormat = 'compact', horizontal = false, onPointClick }, ref) => {
    const containerRef = useRef<HTMLDivElement>(null);
    const chartRef = useRef<echarts.ECharts | null>(null);

    useImperativeHandle(ref, () => ({
      exportPng: (title = 'chart') => {
        if (!chartRef.current) return;
        const url = chartRef.current.getDataURL({
          type: 'png',
          pixelRatio: 2,
          backgroundColor: isDark ? '#111821' : '#ffffff',
        });
        const a = document.createElement('a');
        a.href = url;
        a.download = `${title.replace(/[^a-z0-9_-]/gi, '_').toLowerCase()}.png`;
        a.click();
      },
    }));

    useEffect(() => {
      if (!containerRef.current) return;
      const chart = echarts.init(containerRef.current, undefined, { renderer: 'canvas' });
      chartRef.current = chart;

      const observer = new ResizeObserver(() => {
        chart.resize();
      });
      observer.observe(containerRef.current);

      return () => {
        observer.disconnect();
        chart.dispose();
        chartRef.current = null;
      };
    }, []);

    useEffect(() => {
      const chart = chartRef.current;
      if (!chart || !data) return;

      const textColor = isDark ? '#cbd5e1' : '#334155';
      const mutedColor = isDark ? '#8b9bb0' : '#64748b';
      const splitLineColor = isDark ? 'rgba(148,163,184,0.12)' : 'rgba(15,23,42,0.08)';
      const tooltipBg = isDark ? '#0f172a' : '#ffffff';
      const tooltipBorder = isDark ? '#334155' : '#e2e8f0';

      const baseTooltip: echarts.TooltipComponentOption = {
        backgroundColor: tooltipBg,
        borderColor: tooltipBorder,
        borderWidth: 1,
        textStyle: { color: textColor, fontSize: 12 },
        confine: true,
      };

      let option: echarts.EChartsOption = {};

      if (widgetType === 'pie' || widgetType === 'donut') {
        const items = (data.labels || []).map((lbl: string, i: number) => ({
          name: lbl,
          value: data.values?.[i] ?? 0,
        }));
        option = {
          color: PALETTE,
          tooltip: {
            ...baseTooltip,
            trigger: 'item',
            formatter: (p: any) =>
              `<b>${p.name}</b><br/>${formatMetricValue(p.value, valueFormat)} (${p.percent}%)`,
          },
          legend: {
            type: 'scroll',
            bottom: 0,
            textStyle: { color: mutedColor, fontSize: 11 },
            itemWidth: 10,
            itemHeight: 10,
          },
          series: [
            {
              type: 'pie',
              radius: widgetType === 'donut' ? ['48%', '74%'] : '70%',
              center: ['50%', '44%'],
              avoidLabelOverlap: true,
              itemStyle: {
                borderRadius: widgetType === 'donut' ? 5 : 2,
                borderColor: isDark ? '#111821' : '#ffffff',
                borderWidth: 2,
              },
              label: { show: false },
              emphasis: {
                label: { show: true, fontWeight: 600, fontSize: 12, color: textColor },
              },
              data: items,
            },
          ],
        };
      } else if (widgetType === 'line' || widgetType === 'area') {
        option = {
          color: PALETTE,
          tooltip: {
            ...baseTooltip,
            trigger: 'axis',
            valueFormatter: (v: any) => formatMetricValue(v, valueFormat),
          },
          grid: { left: 12, right: 16, top: 18, bottom: 26, containLabel: true },
          xAxis: {
            type: 'category',
            data: data.labels || [],
            axisLine: { lineStyle: { color: splitLineColor } },
            axisLabel: { color: mutedColor, fontSize: 11, hideOverlap: true },
          },
          yAxis: {
            type: 'value',
            splitLine: { lineStyle: { color: splitLineColor, type: 'dashed' } },
            axisLabel: { color: mutedColor, fontSize: 11, formatter: (v: number) => formatMetricValue(v, valueFormat) },
          },
          series: [
            {
              type: 'line',
              smooth: true,
              showSymbol: (data.labels || []).length <= 24,
              symbolSize: 6,
              lineStyle: { width: 2.5 },
              areaStyle:
                widgetType === 'area'
                  ? {
                      color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                        { offset: 0, color: 'rgba(14,165,233,0.28)' },
                        { offset: 1, color: 'rgba(14,165,233,0.01)' },
                      ]),
                    }
                  : undefined,
              data: data.values || [],
            },
          ],
        };
      } else if (widgetType === 'scatter') {
        const pts = (data.points || []).map((p: any) => [p.x, p.y, p.label || '']);
        option = {
          color: ['#0ea5e9'],
          tooltip: {
            ...baseTooltip,
            trigger: 'item',
            formatter: (p: any) =>
              `${p.data[2] ? `<b>${p.data[2]}</b><br/>` : ''}${data.x_metric}: ${formatMetricValue(p.data[0], 'compact')}<br/>${data.y_metric}: ${formatMetricValue(p.data[1], 'compact')}`,
          },
          grid: { left: 16, right: 20, top: 28, bottom: 32, containLabel: true },
          xAxis: {
            type: 'value',
            name: data.x_metric || '',
            nameLocation: 'middle',
            nameGap: 22,
            nameTextStyle: { color: mutedColor, fontSize: 10 },
            splitLine: { lineStyle: { color: splitLineColor, type: 'dashed' } },
            axisLabel: { color: mutedColor, fontSize: 10, formatter: (v: number) => formatMetricValue(v, 'compact') },
          },
          yAxis: {
            type: 'value',
            name: data.y_metric || '',
            nameGap: 10,
            nameTextStyle: { color: mutedColor, fontSize: 10, align: 'left' },
            splitLine: { lineStyle: { color: splitLineColor, type: 'dashed' } },
            axisLabel: { color: mutedColor, fontSize: 10, formatter: (v: number) => formatMetricValue(v, 'compact') },
          },
          series: [
            {
              type: 'scatter',
              symbolSize: 8,
              itemStyle: { opacity: 0.78 },
              data: pts,
            },
          ],
        };
      } else if (widgetType === 'heatmap') {
        const vals = (data.data || []).map((d: any) => d[2]).filter((v: any) => typeof v === 'number');
        const minV = vals.length ? Math.min(...vals) : 0;
        const maxV = vals.length ? Math.max(...vals) : 1;
        option = {
          tooltip: {
            ...baseTooltip,
            formatter: (p: any) => {
              const x = data.x_labels?.[p.data[0]] ?? '';
              const y = data.y_labels?.[p.data[1]] ?? '';
              return `<b>${x} × ${y}</b><br/>${formatMetricValue(p.data[2], valueFormat)}`;
            },
          },
          grid: { left: 8, right: 12, top: 10, bottom: 48, containLabel: true },
          xAxis: {
            type: 'category',
            data: data.x_labels || [],
            axisLabel: { color: mutedColor, fontSize: 10, rotate: 28, hideOverlap: false },
            splitArea: { show: false },
          },
          yAxis: {
            type: 'category',
            data: data.y_labels || [],
            axisLabel: { color: mutedColor, fontSize: 10 },
          },
          visualMap: {
            min: minV,
            max: maxV === minV ? minV + 1 : maxV,
            show: false,
            inRange: {
              color: isDark ? ['#17202b', '#0369a1', '#0ea5e9', '#10b981'] : ['#f1f5f9', '#bae6fd', '#0ea5e9', '#0369a1'],
            },
          },
          series: [
            {
              type: 'heatmap',
              data: data.data || [],
              itemStyle: { borderColor: isDark ? '#111821' : '#ffffff', borderWidth: 2, borderRadius: 3 },
            },
          ],
        };
      } else {
        // Bar, Histogram, Geo (ranked geographic bar chart)
        const labels = data.labels || [];
        const values = data.values || [];
        const isHoriz = horizontal || widgetType === 'geo';
        option = {
          color: widgetType === 'histogram' ? ['#10b981'] : widgetType === 'geo' ? ['#14b8a6'] : PALETTE,
          tooltip: {
            ...baseTooltip,
            trigger: 'axis',
            axisPointer: { type: 'shadow' },
            valueFormatter: (v: any) => formatMetricValue(v, widgetType === 'histogram' ? 'number' : valueFormat),
          },
          grid: { left: 10, right: 18, top: 14, bottom: 26, containLabel: true },
          xAxis: isHoriz
            ? {
                type: 'value',
                splitLine: { lineStyle: { color: splitLineColor, type: 'dashed' } },
                axisLabel: { color: mutedColor, fontSize: 10, formatter: (v: number) => formatMetricValue(v, valueFormat) },
              }
            : {
                type: 'category',
                data: labels,
                axisLine: { lineStyle: { color: splitLineColor } },
                axisLabel: { color: mutedColor, fontSize: 10, rotate: labels.length > 7 ? 24 : 0, interval: 0, formatter: (v: string) => (v.length > 14 ? `${v.slice(0, 12)}…` : v) },
              },
          yAxis: isHoriz
            ? {
                type: 'category',
                inverse: true,
                data: labels,
                axisLabel: { color: mutedColor, fontSize: 10, formatter: (v: string) => (v.length > 18 ? `${v.slice(0, 16)}…` : v) },
              }
            : {
                type: 'value',
                splitLine: { lineStyle: { color: splitLineColor, type: 'dashed' } },
                axisLabel: { color: mutedColor, fontSize: 10, formatter: (v: number) => formatMetricValue(v, widgetType === 'histogram' ? 'number' : valueFormat) },
              },
          series: [
            {
              type: 'bar',
              barMaxWidth: 34,
              itemStyle: {
                borderRadius: isHoriz ? [0, 5, 5, 0] : [5, 5, 0, 0],
              },
              data: values,
            },
          ],
        };
      }

      chart.setOption(option, true);
      chart.off('click');
      if (onPointClick) {
        chart.on('click', (params: any) => {
          if (params?.name && typeof params.name === 'string') {
            onPointClick(params.name);
          }
        });
      }
    }, [widgetType, data, isDark, valueFormat, horizontal, onPointClick]);

    return <div ref={containerRef} className="w-full h-full min-h-[210px]" />;
  },
);
EChartView.displayName = 'EChartView';
