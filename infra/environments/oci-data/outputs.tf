output "vcn_id" {
  description = "OCID da VCN criada na OCI para acoplamento explícito com oci-k8s"
  value       = module.network.vcn_id
}

output "lb_subnet_id" {
  description = "OCID da sub-rede pública de Load Balancers e API endpoint OKE"
  value       = module.network.public_lb_subnet_id
}

output "oke_subnet_id" {
  description = "OCID da sub-rede privada dos Worker Nodes OKE"
  value       = module.network.private_oke_subnet_id
}

output "db_subnet_id" {
  description = "OCID da sub-rede privada do PostgreSQL"
  value       = module.network.private_db_subnet_id
}

output "postgres_db_system_id" {
  description = "OCID do sistema PostgreSQL gerenciado"
  value       = module.postgres.db_system_id
}

output "postgres_private_ip" {
  description = "Endereço IP privado do endpoint PostgreSQL na OCI"
  value       = module.postgres.private_endpoint_ip
}

output "postgres_admin_username" {
  description = "Nome do usuário administrador PostgreSQL"
  value       = module.postgres.admin_username
}
