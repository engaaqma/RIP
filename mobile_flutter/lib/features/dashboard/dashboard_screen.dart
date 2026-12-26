import 'package:fl_chart/fl_chart.dart';
import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/providers.dart';
import '../../core/state_views.dart';

final dashboardProvider = FutureProvider.autoDispose<Map<String, dynamic>>(
  (ref) => ref.watch(apiClientProvider).getJson('/api/v1/analytics'),
);

class DashboardScreen extends ConsumerWidget {
  const DashboardScreen({super.key});

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final asyncDash = ref.watch(dashboardProvider);

    return asyncDash.when(
      loading: () =>
          const RipLoadingView(message: 'جاري تحميل مؤشرات المطعم...'),
      error: (err, _) => RipErrorView(
        message: err.toString(),
        onRetry: () => ref.invalidate(dashboardProvider),
      ),
      data: (data) {
        final orders = (data['total_orders_count'] as num?) ?? 0;
        if (orders == 0) {
          return const RipEmptyView(
            icon: Icons.bar_chart_rounded,
            title: 'لا توجد مبيعات مسجلة بعد',
            subtitle: 'ارفع أول ملف مبيعات من لوحة الويب لعرض المؤشرات هنا.',
          );
        }

        final currency = (data['base_currency'] as String?) ?? 'YER';
        final totalSales = num.tryParse('${data['total_sales']}') ?? 0;
        final netProfitRaw = data['net_profit'];
        final netProfit = netProfitRaw == null
            ? 'غير متاح (أضف التكلفة)'
            : formatLocalCurrency(num.tryParse('$netProfitRaw') ?? 0, currency);
        final summaryAr = (data['what_happened_today_ar'] as String?) ?? '';
        final dailySeries = (data['daily_series'] as List<dynamic>?) ?? [];

        return RefreshIndicator(
          onRefresh: () async => ref.invalidate(dashboardProvider),
          child: ListView(
            padding: const EdgeInsets.all(14),
            children: [
              Wrap(
                spacing: 10,
                runSpacing: 10,
                children: [
                  _KpiTile(
                    title: 'إجمالي المبيعات',
                    value: formatLocalCurrency(totalSales, currency),
                    icon: Icons.payments_outlined,
                  ),
                  _KpiTile(
                    title: 'صافي الربح',
                    value: netProfit,
                    icon: Icons.trending_up_rounded,
                  ),
                  _KpiTile(
                    title: 'عدد الطلبات',
                    value: '$orders',
                    icon: Icons.receipt_long_outlined,
                  ),
                ],
              ),
              const SizedBox(height: 12),
              if (summaryAr.isNotEmpty)
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'ماذا حدث اليوم؟',
                          style: Theme.of(context).textTheme.titleMedium,
                        ),
                        const SizedBox(height: 6),
                        Text(summaryAr),
                      ],
                    ),
                  ),
                ),
              if (dailySeries.isNotEmpty) ...[
                const SizedBox(height: 12),
                Card(
                  child: Padding(
                    padding: const EdgeInsets.all(14),
                    child: Column(
                      crossAxisAlignment: CrossAxisAlignment.start,
                      children: [
                        Text(
                          'المبيعات اليومية ($currency)',
                          style: Theme.of(context).textTheme.titleMedium,
                        ),
                        const SizedBox(height: 12),
                        SizedBox(
                          height: 180,
                          child: BarChart(
                            BarChartData(
                              borderData: FlBorderData(show: false),
                              titlesData: const FlTitlesData(show: false),
                              barGroups: [
                                for (
                                  var i = 0;
                                  i < dailySeries.length && i < 14;
                                  i++
                                )
                                  BarChartGroupData(
                                    x: i,
                                    barRods: [
                                      BarChartRodData(
                                        toY:
                                            double.tryParse(
                                              '${(dailySeries[i] as Map<String, dynamic>)['total_sales']}',
                                            ) ??
                                            0,
                                        color: Theme.of(
                                          context,
                                        ).colorScheme.primary,
                                        width: 12,
                                        borderRadius: BorderRadius.circular(4),
                                      ),
                                    ],
                                  ),
                              ],
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ],
            ],
          ),
        );
      },
    );
  }
}

class _KpiTile extends StatelessWidget {
  final String title;
  final String value;
  final IconData icon;

  const _KpiTile({
    required this.title,
    required this.value,
    required this.icon,
  });

  @override
  Widget build(BuildContext context) {
    return ConstrainedBox(
      constraints: const BoxConstraints(minWidth: 160, maxWidth: 340),
      child: Card(
        child: Padding(
          padding: const EdgeInsets.all(14),
          child: Row(
            children: [
              Icon(icon, color: Theme.of(context).colorScheme.primary),
              const SizedBox(width: 10),
              Expanded(
                child: Column(
                  crossAxisAlignment: CrossAxisAlignment.start,
                  children: [
                    Text(title, style: Theme.of(context).textTheme.bodySmall),
                    const SizedBox(height: 4),
                    Text(
                      value,
                      style: Theme.of(context).textTheme.titleMedium,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ],
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }
}
