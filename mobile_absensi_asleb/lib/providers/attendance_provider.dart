import 'package:image_picker/image_picker.dart';

import '../models/attendance.dart';
import '../models/schedule.dart';
import '../models/user_profile.dart';
import 'load_state.dart';
import '../services/api_service.dart';

class AttendanceProvider extends SessionNotifier {
  AttendanceProvider(this.api);

  final ApiService api;
  final dashboardState = LoadState();
  final schedulesState = LoadState();
  final historyState = LoadState();
  UserProfile? profile;
  List<String> courses = [];
  List<PraktikumSchedule> todaySchedules = [];
  List<PraktikumSchedule> schedules = [];
  List<AttendanceRecord> history = [];
  Map<String, dynamic>? locationConfig;
  Map<String, dynamic>? honor;

  Future<void> loadDashboard() async {
    await dashboardState.run(notifyListeners, () async {
      final data = await api.dashboard();
      profile = UserProfile.fromJson(
        Map<String, dynamic>.from(data['profile'] as Map),
      );
      courses = List<String>.from(data['mata_kuliah'] as List);
      honor = Map<String, dynamic>.from(data['honor'] as Map? ?? {});
      todaySchedules = (data['jadwal_hari_ini'] as List)
          .map(
            (item) => PraktikumSchedule.fromJson(
              Map<String, dynamic>.from(item as Map),
            ),
          )
          .toList();
    });
  }

  Future<void> loadSchedules() async => schedulesState.run(
    notifyListeners,
    () async => schedules = await api.schedules(),
  );
  Future<void> loadHistory() async => historyState.run(
    notifyListeners,
    () async => history = await api.history(),
  );

  Future<Map<String, dynamic>> loadScheduleDetail(int id) =>
      api.scheduleDetail(id);

  Future<void> ensureLocationConfig() async {
    locationConfig ??= await api.locationConfig();
  }

  Future<AttendanceRecord> checkIn({
    required PraktikumSchedule schedule,
    required PraktikumModule module,
    required XFile photo,
    XFile? video,
  }) async {
    final record = await api.checkIn(
      scheduleId: schedule.id,
      moduleId: module.id,
      photo: photo,
      video: video,
    );
    await Future.wait([loadDashboard(), loadSchedules(), loadHistory()]);
    return record;
  }
}
