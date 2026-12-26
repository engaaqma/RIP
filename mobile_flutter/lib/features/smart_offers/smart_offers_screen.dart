import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';

import '../../core/providers.dart';
import '../../core/state_views.dart';

final offersProvider = FutureProvider.autoDispose<List<dynamic>>((ref) async {
  final res = await ref.watch(apiClientProvider).getJson('/api/v1/offers');
  return (res['items'] as List<dynamic>?) ?? [];
});

class SmartOffersScreen extends ConsumerWidget {
  const SmartOffersScreen({super.key});

  Future<void> _updateStatus(
    BuildContext context,
    WidgetRef ref,
    String offerId,
    String status,
  ) async {
    try {
      await ref.read(apiClientProvider).postJson(
        '/api/v1/offers/$offerId/status',
        {'status': status},
      );
      ref.invalidate(offersProvider);
    } catch (e) {
      if (context.mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(e.toString())));
      }
    }
  }

  Future<void> _sendFeedback(
    BuildContext context,
    WidgetRef ref,
    String offerId,
    String feedback,
  ) async {
    try {
      await ref.read(apiClientProvider).postJson(
        '/api/v1/offers/$offerId/feedback',
        {'feedback': feedback},
      );
      ref.invalidate(offersProvider);
      if (context.mounted) {
        ScaffoldMessenger.of(context).showSnackBar(
          const SnackBar(
            content: Text('شكراً! تم تسجيل تقييمك لتحسين الاقتراحات.'),
          ),
        );
      }
    } catch (e) {
      if (context.mounted) {
        ScaffoldMessenger.of(
          context,
        ).showSnackBar(SnackBar(content: Text(e.toString())));
      }
    }
  }

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final asyncOffers = ref.watch(offersProvider);
    final role = ref.watch(authControllerProvider).role ?? 'viewer';
    final canAct = role == 'owner' || role == 'manager';

    return asyncOffers.when(
      loading: () =>
          const RipLoadingView(message: 'جاري تحميل العروض الذكية...'),
      error: (err, _) => RipErrorView(
        message: err.toString(),
        onRetry: () => ref.invalidate(offersProvider),
      ),
      data: (items) {
        if (items.isEmpty) {
          return const RipEmptyView(
            icon: Icons.local_offer_outlined,
            title: 'لا توجد عروض مقترحة حالياً',
            subtitle: 'تظهر العروض المقترحة هنا عند توفر بيانات كافية.',
          );
        }

        return RefreshIndicator(
          onRefresh: () async => ref.invalidate(offersProvider),
          child: ListView.builder(
            padding: const EdgeInsets.all(14),
            itemCount: items.length,
            itemBuilder: (context, index) {
              final offer = items[index] as Map<String, dynamic>;
              final id = '${offer['id']}';
              final title = '${offer['title_ar'] ?? ''}';
              final status = '${offer['status'] ?? 'new'}';
              final rationale =
                  (offer['rationale'] as Map<String, dynamic>?) ?? {};
              final whyAr = '${rationale['summary_ar'] ?? ''}';
              final confPct =
                  ((num.tryParse('${offer['confidence_score']}') ?? 0) * 100)
                      .round();
              final disc = offer['proposed_discount_pct'];
              final marginNote = offer['margin_protection_note_ar'] as String?;
              final isPending = status == 'new' || status == 'viewed';

              return Card(
                child: Padding(
                  padding: const EdgeInsets.all(14),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Row(
                        children: [
                          Expanded(
                            child: Text(
                              title,
                              style: Theme.of(context).textTheme.titleMedium,
                            ),
                          ),
                          Chip(label: Text('ثقة $confPct%')),
                        ],
                      ),
                      const SizedBox(height: 6),
                      Text('لماذا اقتُرح؟ $whyAr'),
                      if (disc != null) ...[
                        const SizedBox(height: 4),
                        Text('الخصم الآمن المقترح: $disc%'),
                      ],
                      if (marginNote != null && marginNote.isNotEmpty) ...[
                        const SizedBox(height: 4),
                        Text(
                          marginNote,
                          style: Theme.of(context).textTheme.bodySmall,
                        ),
                      ],
                      const SizedBox(height: 10),
                      Wrap(
                        spacing: 8,
                        runSpacing: 8,
                        children: [
                          if (canAct && isPending) ...[
                            FilledButton.icon(
                              onPressed: () =>
                                  _updateStatus(context, ref, id, 'accepted'),
                              icon: const Icon(Icons.check),
                              label: const Text('قبول'),
                            ),
                            OutlinedButton.icon(
                              onPressed: () =>
                                  _updateStatus(context, ref, id, 'rejected'),
                              icon: const Icon(Icons.close),
                              label: const Text('رفض'),
                            ),
                          ],
                          if (canAct) ...[
                            TextButton.icon(
                              onPressed: () =>
                                  _sendFeedback(context, ref, id, 'helpful'),
                              icon: const Icon(Icons.thumb_up_alt_outlined),
                              label: const Text('مفيد'),
                            ),
                            TextButton.icon(
                              onPressed: () => _sendFeedback(
                                context,
                                ref,
                                id,
                                'not_helpful',
                              ),
                              icon: const Icon(Icons.thumb_down_alt_outlined),
                              label: const Text('غير مفيد'),
                            ),
                          ],
                        ],
                      ),
                    ],
                  ),
                ),
              );
            },
          ),
        );
      },
    );
  }
}
