data "aws_availability_zones" "available" {
  state = "available"
}

locals {
  selected_azs           = length(var.availability_zones) >= 2 ? var.availability_zones : slice(data.aws_availability_zones.available.names, 0, max(length(var.public_subnet_cidrs), length(var.private_subnet_cidrs)))
  internal_allowed_cidrs = distinct(concat([var.vpc_cidr], var.public_subnet_cidrs, var.private_subnet_cidrs, var.eks_allowed_cidrs))
}

resource "aws_vpc" "data" {
  cidr_block           = var.vpc_cidr
  enable_dns_support   = true
  enable_dns_hostnames = true

  tags = merge(var.tags, {
    Name = "solidarytech-aws-data-vpc"
  })
}

resource "aws_internet_gateway" "data" {
  vpc_id = aws_vpc.data.id

  tags = merge(var.tags, {
    Name = "solidarytech-aws-data-igw"
  })
}

resource "aws_subnet" "public" {
  count = length(var.public_subnet_cidrs)

  vpc_id                  = aws_vpc.data.id
  cidr_block              = var.public_subnet_cidrs[count.index]
  availability_zone       = local.selected_azs[count.index % length(local.selected_azs)]
  map_public_ip_on_launch = var.associate_public_ip_address

  tags = merge(var.tags, {
    Name                     = "solidarytech-aws-public-${count.index + 1}"
    Tier                     = "public"
    "kubernetes.io/role/elb" = "1"
  })
}

resource "aws_subnet" "private" {
  count = length(var.private_subnet_cidrs)

  vpc_id                  = aws_vpc.data.id
  cidr_block              = var.private_subnet_cidrs[count.index]
  availability_zone       = local.selected_azs[count.index % length(local.selected_azs)]
  map_public_ip_on_launch = false

  tags = merge(var.tags, {
    Name                              = "solidarytech-aws-private-${count.index + 1}"
    Tier                              = "private"
    "kubernetes.io/role/internal-elb" = "1"
  })
}

resource "aws_route_table" "public" {
  vpc_id = aws_vpc.data.id

  route {
    cidr_block = "0.0.0.0/0"
    gateway_id = aws_internet_gateway.data.id
  }

  tags = merge(var.tags, {
    Name = "solidarytech-aws-public-rt"
  })
}

resource "aws_route_table_association" "public" {
  count = length(aws_subnet.public)

  subnet_id      = aws_subnet.public[count.index].id
  route_table_id = aws_route_table.public.id
}

resource "aws_route_table" "private" {
  vpc_id = aws_vpc.data.id

  tags = merge(var.tags, {
    Name = "solidarytech-aws-private-rt"
  })
}

resource "aws_route_table_association" "private" {
  count = length(aws_subnet.private)

  subnet_id      = aws_subnet.private[count.index].id
  route_table_id = aws_route_table.private.id
}

resource "aws_security_group" "pg_replica" {
  name        = "solidarytech-sg-pg-replica"
  description = "Restringe TCP/5432 exclusivamente aos CIDRs autorizados da OCI e as sub-redes internas/EKS da VPC AWS"
  vpc_id      = aws_vpc.data.id

  ingress {
    description = "PostgreSQL 15 via SSL/TLS a partir dos CIDRs autorizados da OCI"
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = var.oci_authorized_cidrs
  }

  ingress {
    description = "PostgreSQL 15 via SSL/TLS a partir das sub-redes internas e do cluster EKS na VPC AWS"
    from_port   = 5432
    to_port     = 5432
    protocol    = "tcp"
    cidr_blocks = local.internal_allowed_cidrs
  }

  egress {
    description = "Replicacao logica PostgreSQL via SSL/TLS para o primario autorizado da OCI"
    from_port   = var.oci_primary_pg_port
    to_port     = var.oci_primary_pg_port
    protocol    = "tcp"
    cidr_blocks = var.oci_authorized_cidrs
  }

  egress {
    description = "HTTPS para repositorios de pacotes, SSM Session Manager e AWS APIs"
    from_port   = 443
    to_port     = 443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "HTTP para espelhos de pacotes Ubuntu durante bootstrap"
    from_port   = 80
    to_port     = 80
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }

  egress {
    description = "Resolucao DNS interna da VPC (UDP)"
    from_port   = 53
    to_port     = 53
    protocol    = "udp"
    cidr_blocks = [var.vpc_cidr]
  }

  egress {
    description = "Resolucao DNS interna da VPC (TCP)"
    from_port   = 53
    to_port     = 53
    protocol    = "tcp"
    cidr_blocks = [var.vpc_cidr]
  }

  tags = merge(var.tags, {
    Name = "solidarytech-sg-pg-replica"
  })
}
