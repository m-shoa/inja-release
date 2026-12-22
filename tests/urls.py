from django.urls import include, path

urlpatterns = [
    path("", include("inja_release.deployment.urls")),
    path("inja-release/", include("inja_release.urls")),
]
