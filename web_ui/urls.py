from django.urls import path
from parser_web import views

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("download/<str:filename>/", views.download_file, name="download_file"),
    path("delete/<str:stem>/", views.delete_history_item, name="delete_history_item"),
    path("clear-history/", views.clear_all_history, name="clear_all_history"),
    path("download-selected/", views.download_selected_excel, name="download_selected_excel"),
    path("delete-batch/<str:filename>/", views.delete_batch_file, name="delete_batch_file"),
    path("delete-sqlite-batch/<str:batch_key>/", views.delete_sqlite_batch, name="delete_sqlite_batch"),
    path("delete-mysql-batch/<str:batch_key>/", views.delete_mysql_batch, name="delete_mysql_batch"),
]
