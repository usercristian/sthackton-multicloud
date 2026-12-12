# Este módulo não cria aws_iam_role nem aws_iam_policy; reutiliza duas roles
# pré-existentes distintas (cluster_role_arn e node_role_arn) compatíveis com
# as restrições IAM do AWS Academy Learner Lab.

resource "aws_ec2_tag" "eks_subnet_cluster_shared" {
  for_each = toset(var.subnet_ids)

  resource_id = each.value
  key         = "kubernetes.io/cluster/${var.cluster_name}"
  value       = "shared"
}

resource "aws_eks_cluster" "main" {
  name     = var.cluster_name
  version  = var.kubernetes_version
  role_arn = var.cluster_role_arn

  vpc_config {
    subnet_ids              = var.subnet_ids
    endpoint_public_access  = true
    endpoint_private_access = true
    public_access_cidrs     = var.public_access_cidrs
  }

  lifecycle {
    precondition {
      condition     = var.cluster_role_arn != var.node_role_arn
      error_message = "cluster_role_arn e node_role_arn devem ser papéis IAM distintos."
    }
  }

  tags = merge(var.tags, {
    Name  = var.cluster_name
    VpcId = var.vpc_id
  })

  depends_on = [aws_ec2_tag.eks_subnet_cluster_shared]
}

resource "aws_eks_node_group" "workers" {
  cluster_name    = aws_eks_cluster.main.name
  node_group_name = "${var.cluster_name}-workers"
  node_role_arn   = var.node_role_arn
  subnet_ids      = var.subnet_ids

  instance_types = var.node_instance_types
  capacity_type  = "ON_DEMAND"
  disk_size      = var.node_disk_size_gb

  scaling_config {
    desired_size = var.node_desired_size
    min_size     = var.node_min_size
    max_size     = var.node_max_size
  }

  update_config {
    max_unavailable = 1
  }

  labels = {
    role     = "workers"
    workload = "solidarytech"
  }

  lifecycle {
    precondition {
      condition     = var.node_role_arn != var.cluster_role_arn
      error_message = "node_role_arn deve ser distinto de cluster_role_arn."
    }
  }

  tags = merge(var.tags, {
    Name = "${var.cluster_name}-workers"
  })
}
