terraform {
  required_version = ">= 1.5"
  required_providers {
    kubernetes = {
      source  = "hashicorp/kubernetes"
      version = ">= 2.20"
    }
  }
}

variable "namespace" {
  type    = string
  default = "lmk"
}

variable "postgres_dsn" {
  type      = string
  sensitive = true
}

resource "kubernetes_namespace" "lmk" {
  metadata {
    name = var.namespace
  }
}

resource "kubernetes_secret" "state" {
  metadata {
    name      = "lmk-state"
    namespace = kubernetes_namespace.lmk.metadata[0].name
  }
  data = {
    dsn = var.postgres_dsn
  }
}

resource "kubernetes_persistent_volume_claim" "workspace" {
  metadata {
    name      = "lmk-workspace"
    namespace = kubernetes_namespace.lmk.metadata[0].name
  }
  spec {
    access_modes = ["ReadWriteOnce"]
    resources {
      requests = {
        storage = "20Gi"
      }
    }
  }
}

output "namespace" {
  value = kubernetes_namespace.lmk.metadata[0].name
}

output "helm_values" {
  value = {
    workspace_claim = kubernetes_persistent_volume_claim.workspace.metadata[0].name
    state_secret    = kubernetes_secret.state.metadata[0].name
  }
}
