from django.urls import path
from parser_web import views, workflow_views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("download/<str:filename>/", views.download_file, name="download_file"),
    path("delete/<str:stem>/", views.delete_history_item, name="delete_history_item"),
    path("clear-history/", views.clear_all_history, name="clear_all_history"),
    path("download-selected/", views.download_selected_excel, name="download_selected_excel"),
    path("delete-batch/<str:filename>/", views.delete_batch_file, name="delete_batch_file"),
    path("delete-sqlite-batch/<str:batch_key>/", views.delete_sqlite_batch, name="delete_sqlite_batch"),
    path("delete-mysql-batch/<str:batch_key>/", views.delete_mysql_batch, name="delete_mysql_batch"),
    # Unified Login & User Upload Portal
    path("customer/login/", workflow_views.customer_login, name="customer_login"),
    path("customer/logout/", workflow_views.customer_logout, name="customer_logout"),
    path("customer/", workflow_views.customer_portal, name="customer_portal"),
    path("customer/status/", workflow_views.customer_status_api, name="customer_status_api"),
    path("customer/delete/", workflow_views.customer_delete_invoice, name="customer_delete_invoice"),
    path("super-dashboard/", workflow_views.super_dashboard, name="super_dashboard"),
    path("admin-dashboard/", workflow_views.admin_dashboard, name="admin_dashboard"),
    path("company-dashboard/", workflow_views.company_dashboard, name="company_dashboard"),
    path("customer/manage-users/", workflow_views.manage_users, name="manage_users"),
    path("company-dashboard/export/", workflow_views.company_export_excel, name="company_export_excel"),
    path("company-dashboard/export/", workflow_views.company_export_excel, name="company_export_excel"),
    path("company-dashboard/download/", workflow_views.company_download_invoice, name="company_download_invoice"),
]