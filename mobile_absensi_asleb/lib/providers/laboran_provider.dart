import 'package:image_picker/image_picker.dart';

import '../models/inventory_item.dart';
import '../models/loan_item.dart';
import '../services/api_exception.dart';
import '../services/api_service.dart';
import 'load_state.dart';

class LaboranProvider extends SessionNotifier {
  LaboranProvider(this.api);

  final ApiService api;
  final dashboardState = LoadState();
  final inventoryState = LoadState();
  final loansState = LoadState();
  bool submitting = false;
  String? error;
  Map<String, dynamic> summary = {};
  List<InventoryItem> inventory = [];
  List<LoanItem> loans = [];
  List<Map<String, dynamic>> locations = [];

  Future<void> loadDashboard() async {
    await dashboardState.run(notifyListeners, () async {
      final data = await api.laboranDashboard();
      summary = Map<String, dynamic>.from(data['summary'] as Map? ?? {});
    });
  }

  Future<void> loadInventory() async {
    await inventoryState.run(notifyListeners, () async {
      final items = await api.laboranInventory();
      locations = await api.laboranLocations();
      inventory = items;
    });
  }

  Future<void> loadLoans() async {
    await loansState.run(
      notifyListeners,
      () async => loans = await api.laboranLoans(),
    );
  }

  Future<bool> createInventory({
    required String name,
    required String category,
    required int quantity,
    required int locationId,
    required String description,
    required List<XFile> photos,
  }) async {
    submitting = true;
    error = null;
    notifyListeners();
    try {
      final item = await api.createLaboranInventory(
        name: name,
        category: category,
        quantity: quantity,
        locationId: locationId,
        description: description,
        photos: photos,
      );
      inventory = [item, ...inventory];
      await loadDashboard();
      return true;
    } on ApiException catch (exception) {
      error = exception.message;
      return false;
    } finally {
      submitting = false;
      notifyListeners();
    }
  }

  Future<InventoryItem> loadInventoryDetail(int id) =>
      api.laboranInventoryDetail(id);

  Future<InventoryItem?> updateInventory({
    required int id,
    required String name,
    required String category,
    required int quantity,
    required int locationId,
    required String description,
  }) async {
    submitting = true;
    error = null;
    notifyListeners();
    try {
      final updated = await api.updateLaboranInventory(
        id: id,
        name: name,
        category: category,
        quantity: quantity,
        locationId: locationId,
        description: description,
      );
      inventory = inventory
          .map((item) => item.id == updated.id ? updated : item)
          .toList();
      await loadDashboard();
      return updated;
    } on ApiException catch (exception) {
      error = exception.message;
      return null;
    } finally {
      submitting = false;
      notifyListeners();
    }
  }

  Future<bool> deleteInventory(int id) async {
    submitting = true;
    error = null;
    notifyListeners();
    try {
      await api.deleteLaboranInventory(id);
      inventory = inventory.where((item) => item.id != id).toList();
      await loadDashboard();
      return true;
    } on ApiException catch (exception) {
      error = exception.message;
      return false;
    } finally {
      submitting = false;
      notifyListeners();
    }
  }

  Future<bool> updateLoanStatus(
    LoanItem loan,
    String status, {
    int? penalty,
  }) async {
    submitting = true;
    error = null;
    notifyListeners();
    try {
      final updated = await api.updateLaboranLoanStatus(
        loan.id,
        status,
        penalty: penalty,
      );
      loans = loans
          .map((item) => item.id == updated.id ? updated : item)
          .toList();
      await Future.wait([
        loadDashboard(),
        if (inventory.isNotEmpty || inventoryState.loading) loadInventory(),
      ]);
      return true;
    } on ApiException catch (exception) {
      error = exception.message;
      return false;
    } finally {
      submitting = false;
      notifyListeners();
    }
  }

  Future<String?> createLostItem({
    required String name,
    required String type,
    required int quantity,
    required String location,
    required String foundDate,
    required String ownerName,
    required String ownerNim,
    XFile? photo,
  }) async {
    submitting = true;
    error = null;
    notifyListeners();
    try {
      return await api.createLaboranLostItem(
        name: name,
        type: type,
        quantity: quantity,
        location: location,
        foundDate: foundDate,
        ownerName: ownerName,
        ownerNim: ownerNim,
        photo: photo,
      );
    } on ApiException catch (exception) {
      error = exception.message;
      return null;
    } finally {
      submitting = false;
      notifyListeners();
    }
  }
}
